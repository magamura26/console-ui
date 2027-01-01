//! A folder as rows: the engine side of the row-source contract of
//! `console_ui/widgets_files.py`.
//!
//! Two states. The *published* state is what the caller sees: rows in one
//! order, the count, totals, `gen`, `epoch`, `loading`, `error`. It changes
//! only inside a call the caller makes: `poll()` publishes what the engine
//! has ready, and `sort()` and `set_sizes()` re-order a small listing at
//! once. Between two
//! calls the same index is the same row. Rows are published in the order
//! asked for and in no other: a page that a scan built in an earlier order
//! is sorted first, in `poll()` when it is small and on an engine thread
//! when it is not, and published then. The *working* state belongs to
//! engine threads: a scan reads and stats the folder and sorts what it has,
//! a sort thread re-orders a large listing, a check looks at the folder's
//! modification time. Each puts its result into a slot, posts the event
//! `("listing", id)` and never touches the published state.
//!
//! Loading. The scan starts with the listing. A first scan publishes pages:
//! after 256 entries, then whenever the number has doubled or a quarter of
//! a second has passed; each page is complete in itself and sorted, and
//! brings a new `epoch`. A later scan (`refresh()`, or a change found by the
//! check) shows nothing until it is done; when it finds the folder as it
//! was, the rows stay and `epoch` does not move. A scan that fails leaves
//! the rows of a listing that was complete and sets `error`; a first scan
//! that fails gives no rows and `error`.
//!
//! `loading` is true from the start of a scan until `poll()` has published
//! its end, but not for the scan a check starts on the off chance: that one
//! is quiet, and shows only when it finds something. While `loading`, a name
//! that is not found is "pending", not "no".
//!
//! `gen` grows with every change a caller can see; `epoch` grows whenever an
//! index may mean another file than before.
//!
//! The check. `poll()` has the folder's modification time looked at when a
//! look is due, on a thread of this listing that ends with the look: at
//! most one per listing, so a folder that does not answer (a share that
//! went away) holds up no other listing. The next look is not due before
//! `check_every`, four times the last scan and four times the last look
//! have passed. A look counts as work (`busy()`) for `CHECK_GRACE` only: a
//! caller that polls often while the engine works need not do so for a
//! look that waits on a network; what the look finds is told by the event.
//!
//! Where a listing goes. The first scan, `refresh()`, the look of the check
//! and the scan it starts all reach the folder the same way
//! (`Provider::list_checked`): a link on the way that leads away from this
//! machine is passed when it is among the pairs of the listing with the text
//! it has at that moment (`ListingOptions::away`, `set_away`, `allow.rs`);
//! any other one ends the scan with the error `network-link` that names the
//! link and its text, and nothing behind the link is asked. So a folder that
//! is shown and is replaced by such a link from outside, or a passed link
//! that is made anew with another text, is not entered by the check, with no
//! key pressed: its look finds no time, the quiet scan ends with
//! `network-link`, the rows that were shown stay as they were, and `error`
//! says why. The pairs are for the way to the folder. A row that is a link
//! which leads away is never looked through, with or without a pair.
//!
//! Panics and locks. A panic in a scan, a sort, a look or a name lookup is
//! caught on its thread: the scan ends with the error `internal`, the sort
//! is given up (the order in effect stays and counts as the one asked for),
//! the look counts as "changed", the name is the number. Every lock is
//! taken through `events::lock`, which goes on with the data of a poisoned
//! mutex; no lock is held across a call into a provider.
//!
//! Order (the one `console_ui.filesource.LocalDirSource` documents, and the
//! differential test in `apps/connav/tests` holds the two together): `..`
//! first; with `dirs_first` the rows with `DIR`, then the others; inside a
//! group ascending by
//!
//! ```text
//! name      lower name, name
//! ext       lower extension, lower name, name
//! mtime     mtime, lower name, name          size, ctime, atime: the same
//! unsorted  the order the provider gave
//! ```
//!
//! "lower" is `Text::lower` (Python's `str.lower()`), strings compare by
//! code point, a value that is not known comes before every value, and
//! `descending` reverses each group, never the groups. Times are compared
//! as the floating-point seconds a row shows, so two files 100 ns apart
//! may tie and then go by name, exactly as in Python. The extension is what
//! follows the last dot of the name, empty without a dot or when the only
//! dot is the first character; it is lowered by itself, not cut out of the
//! lower name (`ΑΣ.Σ` has the extension `σ`, though its lower name ends in
//! `ς`).
//!
//! Counted sizes. A row without a size (a folder) has none in the order
//! `size` either, unless the caller counted it: `set_sizes` takes numbers by
//! name, and such a row is ordered by its number, among the folders or, with
//! `dirs_first` off, among the files too. The row itself, the totals and
//! every other order do not change by it. A name that no row has does
//! nothing, and nothing is looked up because of it. The numbers belong to
//! the listing until the next `set_sizes`, over every scan.
//!
//! Filters: `hidden` off leaves out entries with `HIDDEN`; a mask leaves
//! out the files it does not select, never a folder or a link to one; a
//! `Filter` (size, time, attributes) does the same with what it does not
//! take. A file must pass all of them.

use std::collections::{HashMap, HashSet};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::allow::Allowed;
use crate::engine;
use crate::error::{Code, Error, Result};
use crate::events::{lock, Event};
use crate::filter::Filter;
use crate::location::Location;
use crate::mask::Mask;
use crate::people::{People, Rights};
use crate::provider::{Caps, Control, Entry, Provider, DIR, HIDDEN, PARENT};
use crate::text::Text;

/// The sort keys, in the order `sort_keys()` gives them.
pub const SORT_KEYS: &[&str] = &["name", "ext", "mtime", "size", "unsorted", "ctime", "atime"];

/// Entries before the first page of a first scan.
const FIRST_PAGE: usize = 256;
/// A slow folder shows what it has this often.
const PAGE_GAP: Duration = Duration::from_millis(250);
/// A folder whose modification time is younger than this at the end of a
/// scan is read once more: a change in the same tick of the file system's
/// clock would not move the time.
const YOUNG: Duration = Duration::from_secs(2);
/// A published state with more entries than this is freed on an engine
/// thread, not inside `poll()`.
const DROP_ELSEWHERE: usize = 2048;
/// How long a look at the folder counts as work (see the module text).
const CHECK_GRACE: Duration = Duration::from_millis(250);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum SortKey {
    Name,
    Ext,
    Mtime,
    Size,
    Unsorted,
    Ctime,
    Atime,
}

impl SortKey {
    pub fn parse(s: &str) -> Option<SortKey> {
        Some(match s {
            "name" => SortKey::Name,
            "ext" => SortKey::Ext,
            "mtime" => SortKey::Mtime,
            "size" => SortKey::Size,
            "unsorted" => SortKey::Unsorted,
            "ctime" => SortKey::Ctime,
            "atime" => SortKey::Atime,
            _ => return None,
        })
    }

    pub fn as_str(self) -> &'static str {
        match self {
            SortKey::Name => "name",
            SortKey::Ext => "ext",
            SortKey::Mtime => "mtime",
            SortKey::Size => "size",
            SortKey::Unsorted => "unsorted",
            SortKey::Ctime => "ctime",
            SortKey::Atime => "atime",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Order {
    pub key: SortKey,
    pub descending: bool,
    pub dirs_first: bool,
}

impl Default for Order {
    fn default() -> Order {
        Order { key: SortKey::Name, descending: false, dirs_first: true }
    }
}

/// An order with the counted sizes it is made with (module text, "Counted
/// sizes"). Two are equal when they put the same entries into the same
/// order: the sizes count in the order `size` only. They are compared as
/// the one map they are: `set_sizes` makes a new one only for other numbers.
#[derive(Clone, Default)]
struct Rule {
    order: Order,
    sizes: Arc<HashMap<Text, u64>>,
}

impl PartialEq for Rule {
    fn eq(&self, other: &Rule) -> bool {
        self.order == other.order && (self.order.key != SortKey::Size || Arc::ptr_eq(&self.sizes, &other.sizes))
    }
}

impl Rule {
    /// The size `it` is ordered by.
    fn size_of(&self, it: &Item) -> Option<u64> {
        it.row_size().or_else(|| if self.sizes.is_empty() { None } else { self.sizes.get(&it.name).copied() })
    }
}

#[derive(Clone, Debug)]
pub struct ListingOptions {
    /// Show entries with `HIDDEN`.
    pub hidden: bool,
    /// A Far mask for the files; None: every file.
    pub mask: Option<Text>,
    /// What a file must be besides; the empty filter takes every file.
    pub filter: Filter,
    /// How often `poll()` has the folder's modification time looked at;
    /// None: never.
    pub check_every: Option<Duration>,
    /// A listing of at most this many entries is re-ordered inside
    /// `sort()`; a larger one on an engine thread, published by `poll()`.
    pub sync_limit: usize,
    /// The links on the way to the folder that lead away from this machine
    /// and may be passed (module text, "Where a listing goes"). They count
    /// for every scan and every look of the listing, until `set_away`.
    pub away: Allowed,
}

impl Default for ListingOptions {
    fn default() -> ListingOptions {
        ListingOptions { hidden: true, mask: None, filter: Filter::default(), check_every: Some(Duration::from_secs(1)), sync_limit: 4096, away: Allowed::none() }
    }
}

/// A row as the contract has it: `(name, size, mtime, mode, flags)`.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub name: Text,
    /// Bytes; None for a folder, a link to a folder, and a failed stat.
    pub size: Option<u64>,
    /// Seconds since 1970.
    pub mtime: Option<f64>,
    pub mode: Option<u32>,
    pub flags: u32,
}

/// The answer of `index_of` and `find_prefix`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Found {
    At(usize),
    /// The listing is complete and has no such row.
    Nowhere,
    /// Not known while the folder is being read; `gen` will move.
    Pending,
}

/// The value of an extra column.
#[derive(Clone, Debug, PartialEq)]
pub enum Cell {
    /// Not known (yet).
    Unknown,
    /// Stays empty.
    Empty,
    Text(Text),
    Int(u64),
    Float(f64),
}

/// An extra column: its key, its kind ("text", "number", "time"), the sort
/// key a click on its title asks for, and its width in cells.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Column {
    pub key: &'static str,
    pub kind: &'static str,
    pub sort: Option<&'static str>,
    pub width: Option<u32>,
}

pub const COLUMNS: &[Column] = &[
    Column { key: "owner", kind: "text", sort: None, width: Some(10) },
    Column { key: "group", kind: "text", sort: None, width: Some(10) },
    Column { key: "perms", kind: "text", sort: None, width: Some(10) },
    Column { key: "links", kind: "number", sort: None, width: Some(5) },
    Column { key: "ctime", kind: "time", sort: Some("ctime"), width: None },
    Column { key: "atime", kind: "time", sort: Some("atime"), width: None },
];

/// The columns of a place whose entries are in different folders
/// (`Caps::ORIGIN`, a temp panel): the folder comes first.
const ORIGIN_COLUMNS: &[Column] = &[
    Column { key: "origin", kind: "text", sort: None, width: Some(30) },
    COLUMNS[0],
    COLUMNS[1],
    COLUMNS[2],
    COLUMNS[3],
    COLUMNS[4],
    COLUMNS[5],
];

// ---------------------------------------------------------------------------
/// The moment `wait` from now; None when no clock counts that far (a wait
/// of `Duration::MAX`): never.
fn after(wait: Duration) -> Option<Instant> {
    Instant::now().checked_add(wait)
}

/// Four times `seconds`, a time that was measured; the longest time there
/// is when that cannot be counted.
fn times_four(seconds: f64) -> Duration {
    Duration::try_from_secs_f64(4.0 * seconds).unwrap_or(Duration::MAX)
}

// one entry, with what sorting needs
// ---------------------------------------------------------------------------

#[derive(Debug, PartialEq)]
struct Item {
    name: Text,
    /// The lower-case name when it differs from the name.
    low: Option<Text>,
    /// Where the lower-case extension starts in the lower-case name (its
    /// length when there is none), when it can be read from there.
    ext_at: usize,
    /// The lower-case extension when the lower-case name does not end with
    /// it: the extension is lowered by itself, and a capital sigma becomes
    /// another letter at the end of a word than at the end of an extension.
    ext_own: Option<Text>,
    flags: u32,
    stat: bool,
    size: Option<u64>,
    mtime: Option<f64>,
    mode: Option<u32>,
    uid: Option<u32>,
    gid: Option<u32>,
    owner: Option<Arc<Text>>,
    group: Option<Arc<Text>>,
    people: Option<Arc<People>>,
    nlink: Option<u64>,
    ctime: Option<f64>,
    atime: Option<f64>,
    attrs: u32,
}

/// Nanoseconds as the seconds Python computes: `st_mtime_ns / 1e9`.
fn seconds(ns: i128) -> f64 {
    ns as f64 / 1e9
}

impl Item {
    fn new(e: Entry) -> Item {
        let low = e.name.lower();
        // the extension is cut out of the name and lowered then, as the
        // reference does: `name[dot + 1:].lower()`
        let raw = e.name.as_bytes();
        let ext = match raw.iter().rposition(|&c| c == b'.') {
            Some(dot) if dot > 0 => Text::from_bytes(&raw[dot + 1..]).lower(),
            _ => Text::new(),
        };
        let (ext_at, ext_own) = if low.as_bytes().ends_with(ext.as_bytes()) {
            (low.len() - ext.len(), None)
        } else {
            (low.len(), Some(ext))
        };
        let low = if low == e.name { None } else { Some(low) };
        let stat = e.stat.is_some();
        let s = e.stat.unwrap_or_default();
        Item {
            name: e.name,
            low,
            ext_at,
            ext_own,
            flags: e.flags,
            stat,
            size: s.size,
            mtime: s.mtime_ns.map(seconds),
            mode: s.mode,
            uid: s.uid,
            gid: s.gid,
            owner: s.owner,
            group: s.group,
            people: s.people,
            nlink: s.nlink,
            ctime: s.ctime_ns.map(seconds),
            atime: s.atime_ns.map(seconds),
            attrs: s.attrs,
        }
    }

    fn low(&self) -> &[u8] {
        self.low.as_ref().unwrap_or(&self.name).as_bytes()
    }

    fn ext(&self) -> &[u8] {
        match &self.ext_own {
            Some(ext) => ext.as_bytes(),
            None => &self.low()[self.ext_at..],
        }
    }

    fn is_dir(&self) -> bool {
        self.flags & DIR != 0
    }

    /// The size a row shows.
    fn row_size(&self) -> Option<u64> {
        if self.is_dir() {
            None
        } else {
            self.size
        }
    }

    fn row(&self) -> Row {
        Row { name: self.name.clone(), size: self.row_size(), mtime: self.mtime, mode: self.mode, flags: self.flags }
    }
}

fn parent_row() -> Row {
    Row { name: Text::from(".."), size: None, mtime: None, mode: None, flags: PARENT | DIR }
}

// ---------------------------------------------------------------------------
// sorting
// ---------------------------------------------------------------------------

/// The first eight bytes, as a number that orders like the bytes.
fn prefix(b: &[u8]) -> u64 {
    let mut a = [0u8; 8];
    let n = b.len().min(8);
    a[..n].copy_from_slice(&b[..n]);
    u64::from_be_bytes(a)
}

/// A float as a number that orders like the float (no NaN comes here).
fn float_bits(v: f64) -> u64 {
    let bits = (v + 0.0).to_bits();
    if bits >> 63 == 1 {
        !bits
    } else {
        bits | (1 << 63)
    }
}

fn float_key(v: Option<f64>) -> (u64, u64) {
    match v {
        None => (0, 0),
        Some(v) => (1, float_bits(v)),
    }
}

/// The entries by `rule`: indices into `items`. The one place that decides.
fn arrange(items: &[Arc<Item>], rule: &Rule) -> Vec<u32> {
    let order = rule.order;
    let all = 0..items.len() as u32;
    let mut groups: Vec<Vec<u32>> = if order.dirs_first {
        let (dirs, rest): (Vec<u32>, Vec<u32>) = all.partition(|&i| items[i as usize].is_dir());
        vec![dirs, rest]
    } else {
        vec![all.collect()]
    };
    let mut out = Vec::with_capacity(items.len());
    for group in &mut groups {
        if order.key != SortKey::Unsorted {
            // a pair of numbers decides most comparisons without a look at
            // the entry; the names decide the rest
            let mut keyed: Vec<(u64, u64, u32)> = group
                .iter()
                .map(|&i| {
                    let it = &items[i as usize];
                    let (a, b) = match order.key {
                        SortKey::Name => (prefix(it.low()), 0),
                        SortKey::Ext => (prefix(it.ext()), 0),
                        SortKey::Size => match rule.size_of(it) {
                            None => (0, 0),
                            Some(v) => (1, v),
                        },
                        SortKey::Mtime => float_key(it.mtime),
                        SortKey::Ctime => float_key(it.ctime),
                        SortKey::Atime => float_key(it.atime),
                        SortKey::Unsorted => (0, 0),
                    };
                    (a, b, i)
                })
                .collect();
            let by_ext = order.key == SortKey::Ext;
            keyed.sort_by(|x, y| {
                (x.0, x.1).cmp(&(y.0, y.1)).then_with(|| {
                    let (p, q) = (&items[x.2 as usize], &items[y.2 as usize]);
                    let first = if by_ext { p.ext().cmp(q.ext()) } else { std::cmp::Ordering::Equal };
                    first.then_with(|| p.low().cmp(q.low())).then_with(|| p.name.cmp(&q.name))
                })
            });
            group.clear();
            group.extend(keyed.iter().map(|k| k.2));
        }
        if order.descending {
            group.reverse();
        }
        out.append(group);
    }
    out
}

// ---------------------------------------------------------------------------
// a set of entries, and the set in one order
// ---------------------------------------------------------------------------

/// The entries of one scan, in the provider's order. Never changed once
/// built, so any number of orders and threads share it.
struct Entries {
    items: Vec<Arc<Item>>,
    /// Indices into `items`, sorted by name: for `index_of`.
    by_name: Vec<u32>,
    files: u64,
    dirs: u64,
    bytes: u128,
}

impl Entries {
    fn new(items: Vec<Arc<Item>>) -> Entries {
        let mut by_name: Vec<u32> = (0..items.len() as u32).collect();
        by_name.sort_by(|&a, &b| items[a as usize].name.cmp(&items[b as usize].name));
        let (mut files, mut dirs, mut bytes) = (0u64, 0u64, 0u128);
        for it in &items {
            if it.is_dir() {
                dirs += 1;
            } else {
                files += 1;
                bytes += it.size.unwrap_or(0) as u128;
            }
        }
        Entries { items, by_name, files, dirs, bytes }
    }

    fn same_as(&self, other: &Entries) -> bool {
        self.items.len() == other.items.len() && self.items.iter().zip(&other.items).all(|(a, b)| a == b)
    }
}

/// Entries in one order: what a caller reads rows from.
struct Snap {
    set: Arc<Entries>,
    order: Rule,
    /// Row (without `..`) -> entry.
    perm: Vec<u32>,
    /// Entry -> row (without `..`).
    pos: Vec<u32>,
    parent: bool,
}

impl Snap {
    fn new(set: Arc<Entries>, order: Rule, parent: bool) -> Snap {
        let perm = arrange(&set.items, &order);
        let mut pos = vec![0u32; perm.len()];
        for (row, &entry) in perm.iter().enumerate() {
            pos[entry as usize] = row as u32;
        }
        Snap { set, order, perm, pos, parent }
    }

    fn empty(order: Rule, parent: bool) -> Snap {
        Snap::new(Arc::new(Entries::new(Vec::new())), order, parent)
    }

    fn rearranged(&self, order: Rule) -> Snap {
        Snap::new(self.set.clone(), order, self.parent)
    }

    fn count(&self) -> usize {
        self.perm.len() + self.parent as usize
    }

    /// The entry of row `i`; None for `..` and outside the rows.
    fn item(&self, i: usize) -> Option<&Arc<Item>> {
        let i = i.checked_sub(self.parent as usize)?;
        self.perm.get(i).map(|&e| &self.set.items[e as usize])
    }

    fn is_parent_row(&self, i: usize) -> bool {
        self.parent && i == 0
    }

    fn row(&self, i: usize) -> Option<Row> {
        if self.is_parent_row(i) {
            return Some(parent_row());
        }
        self.item(i).map(|it| it.row())
    }

    fn index_of(&self, name: &Text) -> Option<usize> {
        if self.parent && name.as_bytes() == b".." {
            return Some(0);
        }
        let items = &self.set.items;
        let at = self.set.by_name.binary_search_by(|&e| items[e as usize].name.cmp(name)).ok()?;
        Some(self.pos[self.set.by_name[at] as usize] as usize + self.parent as usize)
    }
}

// ---------------------------------------------------------------------------
// names of owners and groups
// ---------------------------------------------------------------------------

/// `(the provider, group?, number)`.
type NameKey = (usize, bool, u32);

fn provider_key(p: &Arc<dyn Provider>) -> usize {
    Arc::as_ptr(p) as *const () as usize
}

/// The names of users and groups by number, for a whole engine. Each is
/// asked for once, on the `names` worker, because the answer may come from
/// another machine (that of the listed folder); a listing that waits is told
/// when it is there. The provider of this machine reads the files of the
/// system and asks no directory service (`accounts.rs`): an account that is
/// not in them is shown by its number.
pub(crate) struct Names {
    inner: Mutex<NamesInner>,
}

#[derive(Default)]
struct NamesInner {
    known: HashMap<NameKey, Text>,
    waiting: HashMap<NameKey, Vec<Weak<Shared>>>,
}

impl Names {
    pub(crate) fn new() -> Names {
        Names { inner: Mutex::new(NamesInner::default()) }
    }

    fn known(&self, key: &NameKey) -> Option<Text> {
        lock(&self.inner).known.get(key).cloned()
    }

    /// The name when it is known; else None, and `who` is told later.
    fn ask(&self, who: &Arc<Shared>, key: NameKey) -> Option<Text> {
        let first = {
            let mut inner = lock(&self.inner);
            if let Some(name) = inner.known.get(&key) {
                return Some(name.clone());
            }
            let waiters = inner.waiting.entry(key).or_default();
            let first = waiters.is_empty();
            waiters.push(Arc::downgrade(who));
            first
        };
        if first {
            let eng = who.eng.clone();
            let provider = who.provider.clone();
            let asked = who.eng.lookups.submit(&who.eng, move || {
                let (_, group, id) = key;
                // a lookup that panics must not leave the listings waiting
                let name = catch_unwind(AssertUnwindSafe(|| provider.owner_name(id, group)))
                    .ok()
                    .flatten()
                    .unwrap_or_else(|| Text::from(id.to_string()));
                let waiters = {
                    let mut inner = lock(&eng.names.inner);
                    inner.known.insert(key, name);
                    inner.waiting.remove(&key).unwrap_or_default()
                };
                for w in waiters.iter().filter_map(Weak::upgrade) {
                    w.names_ready.store(true, Ordering::Release);
                    w.notify();
                }
            });
            if asked.is_err() {
                // no thread: the number has to do
                let mut inner = lock(&self.inner);
                inner.waiting.remove(&key);
                let name = Text::from(key.2.to_string());
                inner.known.insert(key, name.clone());
                return Some(name);
            }
        }
        None
    }
}

// ---------------------------------------------------------------------------
// the listing
// ---------------------------------------------------------------------------

/// One scan. The listing writes `order`; the scan reads it for each page.
struct Job {
    ctl: Control,
    hidden: bool,
    mask_text: Option<Text>,
    mask: Option<Arc<Mask>>,
    filter: Filter,
    order: Mutex<Rule>,
    /// A first scan: publish pages.
    partial: bool,
    /// Started by a check, not by the caller: not shown as "loading".
    quiet: bool,
}

/// What a scan hands over.
struct Ready {
    /// None: keep the rows that are published.
    snap: Option<Arc<Snap>>,
    done: bool,
    error: Option<Error>,
    stamp: Option<i128>,
    seconds: f64,
    young: bool,
}

struct State {
    front: Arc<Snap>,
    gen: u64,
    epoch: u64,
    /// The order asked for, with the counted sizes there are now;
    /// `front.order` is the one in effect.
    order: Rule,
    hidden: bool,
    mask_text: Option<Text>,
    mask: Option<Arc<Mask>>,
    filter: Filter,
    error: Option<Error>,
    /// A scan has succeeded: later scans show nothing until they are done.
    complete: bool,
    /// A scan has ended, well or not.
    ended: bool,
    job: Option<Arc<Job>>,
    again: bool,
    closed: bool,
    /// What a scan handed over. It stays here while its rows are being
    /// sorted into the order asked for (see `Listing::arranged`).
    ready: Option<Ready>,
    sorted: Option<Arc<Snap>>,
    /// The sort whose result is wanted: the entries it sorts and the order
    /// it makes.
    sorting: Option<(usize, Rule)>,
    /// The listing's sort thread is at work.
    sort_busy: bool,
    /// What the sort thread does next (see `start_sort`).
    sort_next: Option<(Arc<Snap>, Rule)>,
    /// Sort threads started so far.
    #[cfg(test)]
    sort_threads: u32,
    /// A sort that panicked: not tried again.
    sort_failed: Option<(usize, Rule)>,
    stamp: Option<i128>,
    recheck: bool,
    check_every: Option<Duration>,
    next_check: Option<Instant>,
    /// A look at the folder runs since then.
    checking: Option<Instant>,
    /// How long the last look took.
    look: Duration,
    /// A check found that the folder must be read again.
    stale: bool,
    seconds: f64,
    want: (u64, u64),
    names: HashMap<NameKey, Text>,
    names_asked: HashSet<NameKey>,
    /// The names of a server are being read for this listing (`people.rs`),
    /// one for each server its rows are on.
    people_asked: Vec<Arc<People>>,
    sync_limit: usize,
    /// See `ListingOptions::away`.
    away: Allowed,
}

struct Shared {
    id: u64,
    eng: Arc<engine::Shared>,
    provider: Arc<dyn Provider>,
    location: Location,
    path: Text,
    parent: bool,
    caps: Caps,
    state: Mutex<State>,
    /// An event for this listing is in the queue.
    notified: AtomicBool,
    names_ready: AtomicBool,
}

impl Shared {
    fn notify(&self) {
        if !self.notified.swap(true, Ordering::AcqRel) {
            self.eng.events.push(Event::new("listing", self.id));
        }
    }

    /// The folder's modification time, when the provider can tell cheaply.
    /// Asked the way a scan goes (`ListingOptions::away`): a folder that
    /// became a link which leads away has no time, and the scan that follows
    /// ends with `network-link`.
    fn stamp(&self) -> Option<i128> {
        if !self.caps.has(Caps::WATCH) {
            return None;
        }
        self.provider.watch_time_checked(&self.path, &self.away(), &Control::new())
    }

    fn away(&self) -> Allowed {
        lock(&self.state).away.clone()
    }

    /// Starts a scan; the state is locked by the caller. `quiet`: on the
    /// off chance, after a check (see the module text).
    fn start(self: &Arc<Self>, st: &mut State, quiet: bool) {
        if let Some(old) = st.job.take() {
            old.ctl.cancel();
        }
        st.again = false;
        st.ready = None;
        st.stale = false;
        let job = Arc::new(Job {
            ctl: Control::new(),
            hidden: st.hidden,
            mask_text: st.mask_text.clone(),
            mask: st.mask.clone(),
            filter: st.filter.clone(),
            order: Mutex::new(st.order.clone()),
            partial: !st.complete,
            // a listing that shows no good scan yet has nothing to keep quiet
            quiet: quiet && st.complete,
        });
        st.job = Some(job.clone());
        let me = self.clone();
        if let Err(e) = self.eng.spawn("scan", move || scan(me, job)) {
            // no thread: the scan ends at once, with that error
            st.ready = Some(Ready { snap: None, done: true, error: Some(e), stamp: None, seconds: 0.0, young: false });
            self.notify();
        }
    }

    /// Hands a result of `job` to the listing, unless the job was dropped.
    fn offer(&self, job: &Arc<Job>, ready: Ready) {
        let old = {
            let mut st = lock(&self.state);
            let current = st.job.as_ref().is_some_and(|j| Arc::ptr_eq(j, job));
            if st.closed || !current {
                return;
            }
            st.ready.replace(ready)
        };
        drop(old); // a page nobody took, freed here and not under the lock
        self.notify();
    }

    /// Has an engine thread put the rows of `from` into the order asked
    /// for; the state is locked by the caller. A call for other rows or
    /// another order makes the result of the earlier one void.
    ///
    /// One thread sorts for a listing, and one request waits for it: a
    /// call that comes while a sort runs takes the place of the request
    /// that waited, and the thread goes on with it when it is done. So a
    /// caller that asks for one order after another (a key held down)
    /// starts one thread, not one for each call, and the rows are held
    /// three times at the most (shown, in the sort, waiting).
    fn start_sort(self: &Arc<Self>, st: &mut State, from: &Arc<Snap>) {
        let want = Some((set_key(from), st.order.clone()));
        if from.order == st.order || st.sorting == want || st.sort_failed == want {
            return;
        }
        if st.sorted.as_ref().is_some_and(|s| Arc::ptr_eq(&s.set, &from.set) && s.order == st.order) {
            return; // done already; `poll()` has not taken it yet
        }
        st.sorting = want;
        if st.sort_busy {
            st.sort_next = Some((from.clone(), st.order.clone()));
            return;
        }
        st.sort_busy = true;
        #[cfg(test)]
        {
            st.sort_threads += 1;
        }
        let me = self.clone();
        let mut work = (from.clone(), st.order.clone());
        let order = st.order.clone();
        let started = self.eng.spawn("sort", move || loop {
            let (rows, order) = work;
            let want = Some((set_key(&rows), order.clone()));
            let made = catch_unwind(AssertUnwindSafe(|| Arc::new(rows.rearranged(order)))).ok();
            drop(rows);
            let next = {
                let mut st = lock(&me.state);
                if st.sorting == want {
                    st.sorting = None;
                    match made {
                        Some(made) => st.sorted = Some(made),
                        None => st.sort_failed = want,
                    }
                }
                let next = st.sort_next.take();
                if next.is_none() {
                    st.sort_busy = false;
                }
                next
            };
            me.notify();
            match next {
                Some(next) => work = next,
                None => break,
            }
        });
        if started.is_err() {
            // no thread: do it here, late is worse than slow
            st.sort_busy = false;
            st.sort_next = None;
            st.sorting = None;
            st.sorted = Some(Arc::new(from.rearranged(order)));
            self.notify();
        }
    }

    /// The rows of `ready` in the order asked for, as `poll()` may publish
    /// them: `Some(None)` when it brings no rows, None while they are being
    /// sorted (the caller keeps `ready` and asks again). The state is locked
    /// by the caller.
    fn arranged(self: &Arc<Self>, st: &mut State, ready: &Ready) -> Option<Option<Arc<Snap>>> {
        let Some(snap) = &ready.snap else {
            return Some(None);
        };
        if snap.order == st.order {
            return Some(Some(snap.clone()));
        }
        if snap.perm.len() <= st.sync_limit {
            return Some(Some(Arc::new(snap.rearranged(st.order.clone()))));
        }
        if st.sorted.as_ref().is_some_and(|s| Arc::ptr_eq(&s.set, &snap.set) && s.order == st.order) {
            return Some(st.sorted.take());
        }
        if st.sort_failed == Some((set_key(snap), st.order.clone())) {
            // the sort panicked: the order the rows have is the order now
            st.sort_failed = None;
            st.order = snap.order.clone();
            if let Some(job) = &st.job {
                *lock(&job.order) = snap.order.clone();
            }
            return Some(Some(snap.clone()));
        }
        self.start_sort(st, snap);
        None
    }

    /// Publishes what a scan handed over, with its rows as `arranged` gave
    /// them. True when a caller can see a change. The state is locked by the
    /// caller; what is replaced goes to `old`, to be freed elsewhere.
    fn publish(self: &Arc<Self>, st: &mut State, ready: Ready, rows: Option<Arc<Snap>>, old: &mut Vec<Arc<Snap>>) -> bool {
        // the end of a scan the caller knows of is news in itself:
        // "loading" turns false
        let mut news = is_loading(st);
        if let Some(rows) = rows {
            old.push(std::mem::replace(&mut st.front, rows));
            st.epoch += 1;
            news = true;
        }
        old.extend(ready.snap);
        if ready.done {
            news |= st.error != ready.error;
            // a scan that failed leaves a listing that never was complete
            // incomplete: its next scan shows pages again
            st.complete |= ready.error.is_none();
            st.ended = true;
            st.error = ready.error;
            st.stamp = ready.stamp;
            st.recheck = ready.young;
            st.seconds = ready.seconds;
            st.job = None;
            if st.again {
                self.start(st, false);
            } else if let Some(every) = st.check_every {
                // a folder that answers slowly, to a scan or to a look, is
                // asked seldom
                let mut wait = every.max(times_four(ready.seconds)).max(st.look.saturating_mul(4));
                if ready.young {
                    wait = wait.max(YOUNG);
                }
                st.next_check = after(wait);
            }
        }
        news
    }
}

/// The entries of `snap` as a number, to tell one set from another.
fn set_key(snap: &Snap) -> usize {
    Arc::as_ptr(&snap.set) as usize
}

/// See `Listing::loading`.
fn is_loading(st: &State) -> bool {
    st.job.as_ref().is_some_and(|j| !j.quiet || st.again)
}

fn now_ns() -> i128 {
    match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    }
}

/// The body of a scan thread. A panic anywhere in it ends the scan with the
/// error `internal`, so that the listing never loads for ever.
fn scan(shared: Arc<Shared>, job: Arc<Job>) {
    let whole = catch_unwind(AssertUnwindSafe(|| scan_folder(&shared, &job)));
    if whole.is_ok() || job.ctl.is_cancelled() {
        return;
    }
    let error = Error::new(Code::Internal).with_path(&shared.path).with_detail("the scan panicked");
    let order = lock(&job.order).clone();
    // a first scan that fails shows nothing; a later one keeps the rows
    let snap = if job.partial {
        let parent = shared.parent;
        catch_unwind(move || Arc::new(Snap::empty(order, parent))).ok()
    } else {
        None
    };
    shared.offer(&job, Ready { snap, done: true, error: Some(error), stamp: None, seconds: 0.0, young: false });
}

fn scan_folder(shared: &Arc<Shared>, job: &Arc<Job>) {
    let began = Instant::now();
    // before the scan: a change during it is seen by the next check
    let stamp = shared.stamp();
    let mut items: Vec<Arc<Item>> = Vec::new();
    let listed = {
        let mut last = Instant::now();
        let (mut shown, mut due, mut gap) = (0usize, FIRST_PAGE, PAGE_GAP);
        shared.provider.list_checked(&shared.path, &shared.away(), &job.ctl, &mut |entry| {
            job.ctl.check()?;
            let hidden_out = entry.flags & HIDDEN != 0 && !job.hidden;
            let fits = |e: &Entry| job.mask.as_ref().is_none_or(|m| m.matches(&e.name)) && job.filter.takes(e);
            if !hidden_out && (entry.is_dir() || fits(&entry)) {
                items.push(Arc::new(Item::new(entry)));
            }
            if job.partial && items.len() > shown && (items.len() >= due || last.elapsed() >= gap) {
                // twice as many each time, so all the sorts together cost
                // about as much as the last one
                let t0 = Instant::now();
                let order = lock(&job.order).clone();
                let snap = Snap::new(Arc::new(Entries::new(items.clone())), order, shared.parent);
                shared.offer(
                    job,
                    Ready { snap: Some(Arc::new(snap)), done: false, error: None, stamp: None, seconds: 0.0, young: false },
                );
                last = Instant::now();
                shown = items.len();
                due = 2 * items.len();
                gap = PAGE_GAP.max(4 * (last - t0));
            }
            Ok(())
        })
    };
    if job.ctl.is_cancelled() {
        return;
    }
    let error = listed.err();
    let order = lock(&job.order).clone();
    let snap = if error.is_some() {
        // a first scan that fails shows nothing; a later one keeps the rows
        job.partial.then(|| Arc::new(Snap::empty(order, shared.parent)))
    } else {
        let set = Entries::new(items);
        let front = lock(&shared.state).front.clone();
        if !job.partial && set.same_as(&front.set) {
            None
        } else {
            Some(Arc::new(Snap::new(Arc::new(set), order, shared.parent)))
        }
    };
    let young = stamp.is_some_and(|s| (now_ns() - s).abs() < YOUNG.as_nanos() as i128);
    let seconds = began.elapsed().as_secs_f64();
    shared.offer(job, Ready { snap, done: true, error, stamp, seconds, young });
}

/// A folder being listed. Dropping it stops its scan.
pub struct Listing {
    shared: Arc<Shared>,
}

impl Listing {
    pub(crate) fn start(
        eng: &Arc<engine::Shared>,
        provider: Arc<dyn Provider>,
        location: Location,
        path: Text,
        options: ListingOptions,
    ) -> Result<Listing> {
        let mask = match &options.mask {
            Some(text) => Some(Arc::new(Mask::parse(text, false)?)),
            None => None,
        };
        let parent = location.parent().is_some();
        let order = Rule::default();
        let caps = provider.caps_at(&path);
        let shared = Arc::new(Shared {
            id: eng.next_id(),
            eng: eng.clone(),
            provider,
            location,
            path,
            parent,
            caps,
            state: Mutex::new(State {
                front: Arc::new(Snap::empty(order.clone(), parent)),
                gen: 0,
                epoch: 0,
                order,
                hidden: options.hidden,
                mask_text: options.mask,
                mask,
                filter: options.filter,
                error: None,
                complete: false,
                ended: false,
                job: None,
                again: false,
                closed: false,
                ready: None,
                sorted: None,
                sorting: None,
                sort_busy: false,
                sort_next: None,
                #[cfg(test)]
                sort_threads: 0,
                sort_failed: None,
                stamp: None,
                recheck: false,
                check_every: options.check_every,
                next_check: None,
                checking: None,
                look: Duration::ZERO,
                stale: false,
                seconds: 0.0,
                want: (0, 0),
                names: HashMap::new(),
                names_asked: HashSet::new(),
                people_asked: Vec::new(),
                sync_limit: options.sync_limit,
                away: options.away,
            }),
            notified: AtomicBool::new(false),
            names_ready: AtomicBool::new(false),
        });
        {
            let mut st = lock(&shared.state);
            shared.start(&mut st, false);
        }
        Ok(Listing { shared })
    }

    fn front(&self) -> Arc<Snap> {
        lock(&self.shared.state).front.clone()
    }

    /// Gives the listing other links it may pass (`ListingOptions::away`),
    /// in the place of those it had. They count from the next scan and the
    /// next look on; nothing is read again because of it, so a caller that
    /// wants to see the folder now calls `refresh`.
    pub fn set_away(&self, away: Allowed) {
        lock(&self.shared.state).away = away;
    }

    /// The id the event `("listing", id)` carries.
    pub fn id(&self) -> u64 {
        self.shared.id
    }

    pub fn location(&self) -> &Location {
        &self.shared.location
    }

    /// Is the creation time what the column `ctime` shows (else: the time
    /// of the last change of the entry)?
    pub fn ctime_is_birth(&self) -> bool {
        self.shared.caps.has(Caps::BIRTH_TIME)
    }

    /// The number of rows, `..` included.
    pub fn count(&self) -> usize {
        self.front().count()
    }

    pub fn row(&self, i: usize) -> Option<Row> {
        self.front().row(i)
    }

    /// The rows `lo .. hi-1` that exist.
    pub fn rows(&self, lo: usize, hi: usize) -> Vec<Row> {
        let front = self.front();
        let hi = hi.min(front.count());
        (lo..hi).filter_map(|i| front.row(i)).collect()
    }

    /// The window the caller shows. A provider that loads by windows would
    /// load it; every provider so far holds all rows, so this only notes it.
    pub fn want(&self, first: u64, n: u64) {
        lock(&self.shared.state).want = (first, n);
    }

    pub fn wanted(&self) -> (u64, u64) {
        lock(&self.shared.state).want
    }

    pub fn gen(&self) -> u64 {
        lock(&self.shared.state).gen
    }

    pub fn epoch(&self) -> u64 {
        lock(&self.shared.state).epoch
    }

    /// True from the start of a scan until `poll()` has published its end;
    /// not for a quiet scan (see the module text).
    pub fn loading(&self) -> bool {
        is_loading(&lock(&self.shared.state))
    }

    /// True while anything is on its way: a scan, a sort, a name that is
    /// being looked up, a result that `poll()` has not published yet, or a
    /// look at the folder that began less than `CHECK_GRACE` ago. A look
    /// that takes longer waits for a disk or a network: it is no reason to
    /// poll often, and the event tells when it found something.
    pub fn busy(&self) -> bool {
        let st = lock(&self.shared.state);
        st.job.is_some()
            || st.ready.is_some()
            || st.sorted.is_some()
            || (st.front.order != st.order && !st.closed)
            || st.checking.is_some_and(|since| since.elapsed() < CHECK_GRACE)
            || st.stale
            || !st.names_asked.is_empty()
            || !st.people_asked.is_empty()
            || self.shared.names_ready.load(Ordering::Acquire)
    }

    /// The error of the last scan that finished, or None.
    pub fn error(&self) -> Option<Error> {
        lock(&self.shared.state).error.clone()
    }

    /// How long the last complete scan took.
    pub fn seconds(&self) -> f64 {
        lock(&self.shared.state).seconds
    }

    /// The order asked for and the order in effect.
    pub fn orders(&self) -> (Order, Order) {
        let st = lock(&self.shared.state);
        (st.order.order, st.front.order.order)
    }

    /// Asks for an order. It is in effect on return, and `epoch` has moved
    /// by one, exactly when it is not the order in effect already and the
    /// rows that are published are at most `sync_limit` (without `..`):
    /// then the answer is true. Else the answer is false and `epoch` stays:
    /// either nothing changed, or the published rows are more than
    /// `sync_limit`, an engine thread sorts them and a later `poll()` puts
    /// the order in effect with one move of `epoch`. In both cases whatever
    /// `poll()` publishes from now on is in this order, the rows of a scan
    /// that ended before the call included: the order in effect is always
    /// one that was asked for, and never an earlier one again.
    pub fn sort(&self, order: Order) -> bool {
        self.ask(|rule| rule.order = order)
    }

    /// The sizes the caller counted, by the name of the row, in the place
    /// of those it gave before (module text, "Counted sizes"). The rows
    /// are put in order again as `sort` does it, with the same answer:
    /// nothing happens when the order in effect is not by size, or when
    /// the numbers are the ones there were.
    pub fn set_sizes(&self, sizes: HashMap<Text, u64>) -> bool {
        self.ask(|rule| {
            if *rule.sizes != sizes {
                rule.sizes = Arc::new(sizes);
            }
        })
    }

    /// Changes the order asked for; see `sort`.
    fn ask(&self, change: impl FnOnce(&mut Rule)) -> bool {
        let old = {
            let mut st = lock(&self.shared.state);
            change(&mut st.order);
            let order = st.order.clone();
            st.sort_failed = None;
            if let Some(job) = &st.job {
                *lock(&job.order) = order.clone();
            }
            if st.front.order == order {
                // the rows shown are right; a result that waits is seen to
                // by `poll()`
                if st.sorted.as_ref().is_some_and(|s| Arc::ptr_eq(&s.set, &st.front.set)) {
                    st.sorted = None;
                }
                st.sorting = None;
                st.sort_next = None;
                return false;
            }
            if st.front.perm.len() > st.sync_limit {
                // rows that wait to be published replace these anyway
                let coming = st.ready.as_ref().is_some_and(|r| r.snap.is_some());
                if !st.closed && !coming {
                    let front = st.front.clone();
                    self.shared.start_sort(&mut st, &front);
                }
                return false;
            }
            let fresh = Arc::new(st.front.rearranged(order));
            st.epoch += 1;
            st.gen += 1;
            std::mem::replace(&mut st.front, fresh)
        };
        drop(old);
        true
    }

    /// Reads the folder again. A scan that runs is finished first and
    /// followed by another; it is dropped only when the filter changed
    /// since it began.
    pub fn refresh(&self) {
        let mut st = lock(&self.shared.state);
        if st.closed {
            return;
        }
        let same = st.job.as_ref().is_some_and(|j| j.hidden == st.hidden && j.mask_text == st.mask_text && j.filter == st.filter);
        if same {
            st.again = true;
        } else {
            self.shared.start(&mut st, false);
        }
    }

    /// Sets the filter the next `refresh()` uses.
    pub fn set_filter(&self, hidden: bool, mask: Option<Text>, filter: Filter) -> Result<()> {
        let compiled = match &mask {
            Some(text) => Some(Arc::new(Mask::parse(text, false)?)),
            None => None,
        };
        let mut st = lock(&self.shared.state);
        st.hidden = hidden;
        st.mask_text = mask;
        st.mask = compiled;
        st.filter = filter;
        Ok(())
    }

    pub fn filter(&self) -> (bool, Option<Text>, Filter) {
        let st = lock(&self.shared.state);
        (st.hidden, st.mask_text.clone(), st.filter.clone())
    }

    /// How often `poll()` has the folder looked at; None: never.
    pub fn set_check_every(&self, every: Option<Duration>) {
        let mut st = lock(&self.shared.state);
        st.check_every = every;
        st.next_check = every.and_then(after);
    }

    /// Stops a running scan and reads the folder no more. The rows stay.
    pub fn close(&self) {
        let mut st = lock(&self.shared.state);
        st.closed = true;
        if let Some(job) = st.job.take() {
            job.ctl.cancel();
        }
        st.again = false;
        st.ready = None;
        st.sorted = None;
        st.sorting = None;
        st.sort_next = None;
        st.sort_failed = None;
        st.stale = false;
    }

    /// Sort threads this listing has started.
    #[cfg(test)]
    pub(crate) fn sort_threads(&self) -> u32 {
        lock(&self.shared.state).sort_threads
    }

    /// Publishes what the engine has ready and, when the time has come,
    /// has the folder's modification time looked at (on an engine thread).
    /// True when something a caller can see changed.
    pub fn poll(&self) -> bool {
        let shared = &self.shared;
        shared.notified.store(false, Ordering::Release);
        let mut changed = false;
        let mut old: Vec<Arc<Snap>> = Vec::new();
        {
            let mut st = lock(&shared.state);
            if let Some(ready) = st.ready.take() {
                match shared.arranged(&mut st, &ready) {
                    Some(rows) => changed |= shared.publish(&mut st, ready, rows, &mut old),
                    // its rows are being sorted: nothing of it shows yet
                    None => st.ready = Some(ready),
                }
            }
            if let Some(sorted) = st.sorted.take() {
                let fits = Arc::ptr_eq(&sorted.set, &st.front.set) && sorted.order == st.order;
                let waits = st.ready.as_ref().and_then(|r| r.snap.as_ref()).is_some_and(|s| Arc::ptr_eq(&s.set, &sorted.set));
                if fits && st.front.order != st.order {
                    old.push(std::mem::replace(&mut st.front, sorted));
                    st.epoch += 1;
                    changed = true;
                } else if waits && sorted.order == st.order {
                    st.sorted = Some(sorted);
                } else {
                    old.push(sorted);
                }
            }
            if st.front.order != st.order && !st.closed {
                let front = st.front.clone();
                if st.sort_failed == Some((set_key(&front), st.order.clone())) {
                    // the sort panicked: the order in effect is the order
                    st.sort_failed = None;
                    st.order = front.order.clone();
                    if let Some(job) = &st.job {
                        *lock(&job.order) = front.order.clone();
                    }
                } else if st.ready.as_ref().is_none_or(|r| r.snap.is_none()) {
                    // (rows that wait to be published replace these anyway)
                    shared.start_sort(&mut st, &front);
                }
            }
            if shared.names_ready.swap(false, Ordering::AcqRel) {
                let asked: Vec<NameKey> = st.names_asked.iter().copied().collect();
                for key in asked {
                    if let Some(name) = shared.eng.names.known(&key) {
                        st.names_asked.remove(&key);
                        st.names.insert(key, name);
                        changed = true;
                    }
                }
                let before = st.people_asked.len();
                st.people_asked.retain(|people| people.is_read_for());
                changed |= st.people_asked.len() != before;
            }
            if st.stale {
                st.stale = false;
                if st.job.is_none() && !st.closed {
                    shared.start(&mut st, true);
                }
            } else {
                self.check_if_due(&mut st);
            }
            if changed {
                st.gen += 1;
            }
        }
        // freeing a hundred thousand entries takes milliseconds: not here.
        // When no thread starts, the closure is dropped, and they are freed
        // here after all.
        if old.iter().any(|s| s.perm.len() > DROP_ELSEWHERE) {
            let _ = shared.eng.spawn("free", move || drop(old));
        }
        changed
    }

    /// Starts a look at the folder when one is due; the state is locked.
    /// The look has a thread of its own (see the module text).
    fn check_if_due(&self, st: &mut State) {
        let due = st.next_check.is_some_and(|t| Instant::now() >= t);
        if !due || st.closed || !st.ended || st.job.is_some() || st.checking.is_some() || st.check_every.is_none() {
            return;
        }
        if !self.shared.caps.has(Caps::WATCH) {
            st.next_check = None;
            return;
        }
        st.checking = Some(Instant::now());
        let me = self.shared.clone();
        let started = crate::sys::spawn_in("check", None, &self.shared.eng.threads, move || {
            let began = Instant::now();
            // a look that panics found a folder that is not as it was
            let looked = catch_unwind(AssertUnwindSafe(|| me.stamp()));
            let took = began.elapsed();
            let stale = {
                let mut st = lock(&me.state);
                st.checking = None;
                st.look = took;
                let changed = looked.as_ref().map_or(true, |stamp| *stamp != st.stamp);
                let stale = !st.closed && st.job.is_none() && (changed || st.recheck);
                st.stale = stale;
                // not again before the time a scan and a look need has
                // passed four times: a folder that answers slowly is asked
                // seldom
                let scan = times_four(st.seconds);
                st.next_check = st.check_every.and_then(|e| after(e.max(scan).max(took.saturating_mul(4))));
                stale
            };
            if stale {
                me.notify();
            }
        });
        if started.is_err() {
            st.checking = None;
        }
    }

    fn unknown(&self, st: &State) -> Found {
        if is_loading(st) {
            Found::Pending
        } else {
            Found::Nowhere
        }
    }

    /// The index of the row called `name`.
    pub fn index_of(&self, name: &Text) -> Found {
        let st = lock(&self.shared.state);
        match st.front.index_of(name) {
            Some(i) => Found::At(i),
            None => self.unknown(&st),
        }
    }

    /// The first row at or after `start` (at or before it when `forward` is
    /// false), wrapping, whose name starts with `prefix` in any case. `..`
    /// is never the answer; a `start` outside the rows is brought inside.
    pub fn find_prefix(&self, prefix: &Text, start: i64, forward: bool) -> Found {
        let (front, unknown) = {
            let st = lock(&self.shared.state);
            (st.front.clone(), self.unknown(&st))
        };
        let n = front.count();
        if n == 0 {
            return unknown;
        }
        let q = prefix.lower();
        let q = q.as_bytes();
        let start = start.clamp(0, n as i64 - 1) as usize;
        let hit = |i: &usize| front.item(*i).is_some_and(|it| it.low().starts_with(q));
        let found = if forward {
            (start..n).chain(0..start).find(hit)
        } else {
            (0..=start).rev().chain((start + 1..n).rev()).find(hit)
        };
        found.map_or(unknown, Found::At)
    }

    /// The names a mask selects, folders included, never `..`, in the order
    /// of the rows. None while the folder is read and no scan of it has
    /// succeeded yet (the first scan, or one after scans that failed):
    /// `index_of` says "not known yet" then, too. After a scan that
    /// succeeded, while the folder is read again: the names of the rows that
    /// are shown. The match runs on the published rows, outside the lock.
    pub fn names_matching(&self, mask: &Mask) -> Option<Vec<Text>> {
        let front = {
            let st = lock(&self.shared.state);
            if !st.complete && st.job.is_some() {
                return None;
            }
            st.front.clone()
        };
        Some(
            front
                .perm
                .iter()
                .map(|&e| &front.set.items[e as usize])
                .filter(|it| mask.matches(&it.name))
                .map(|it| it.name.clone())
                .collect(),
        )
    }

    /// `(files, folders, bytes)` of the rows without `..`. Rows with `DIR`
    /// count as folders; bytes are the sizes of the others, a link counting
    /// as itself and an unknown size as 0. While the folder is being read:
    /// of what is published so far.
    pub fn totals(&self) -> (u64, u64, u128) {
        let front = self.front();
        (front.set.files, front.set.dirs, front.set.bytes)
    }

    pub fn columns(&self) -> &'static [Column] {
        if self.shared.caps.has(Caps::ORIGIN) {
            return ORIGIN_COLUMNS;
        }
        COLUMNS
    }

    /// The value of the extra column `column` in row `i`. A column that
    /// does not exist, and every column of `..`, is empty; a row that does
    /// not exist and an entry whose stat failed are unknown.
    pub fn cell(&self, i: usize, column: &str) -> Cell {
        if !self.columns().iter().any(|c| c.key == column) {
            return Cell::Empty;
        }
        let mut st = lock(&self.shared.state);
        if st.front.is_parent_row(i) {
            return Cell::Empty;
        }
        let Some(it) = st.front.item(i).cloned() else {
            return Cell::Unknown;
        };
        if column == "origin" {
            // also for a row that was not looked at; and not under the lock
            drop(st);
            return self.shared.provider.origin(&self.shared.path, &it.name).map_or(Cell::Empty, Cell::Text);
        }
        if !it.stat {
            return Cell::Unknown;
        }
        let float = |v: Option<f64>| v.map_or(Cell::Unknown, Cell::Float);
        match column {
            "owner" => self.name_cell(&mut st, &it, it.owner.as_ref(), it.uid, false),
            "group" => self.name_cell(&mut st, &it, it.group.as_ref(), it.gid, true),
            "perms" => {
                if self.shared.caps.has(Caps::WIN_ATTRS) {
                    Cell::Text(Text::from(attribute_letters(it.attrs)))
                } else {
                    it.mode.map_or(Cell::Empty, |m| Cell::Text(Text::from(filemode(m))))
                }
            }
            "links" => it.nlink.map_or(Cell::Unknown, Cell::Int),
            "ctime" => float(it.ctime),
            "atime" => float(it.atime),
            _ => Cell::Empty,
        }
    }

    /// An owner or group cell: the name the entry brought, or the name of
    /// its number, which is unknown until a `poll()` after it was found. The
    /// number on a server is shown until its name is there, and it is never
    /// looked up on this machine.
    fn name_cell(&self, st: &mut State, it: &Item, own: Option<&Arc<Text>>, id: Option<u32>, group: bool) -> Cell {
        if let Some(name) = own {
            return Cell::Text((**name).clone());
        }
        let Some(id) = id else {
            return Cell::Empty;
        };
        if let Some(people) = &it.people {
            self.ask_people(st, people);
            return Cell::Text(people.name(id, group).unwrap_or_else(|| Text::from(id.to_string())));
        }
        let key = (provider_key(&self.shared.provider), group, id);
        if let Some(name) = st.names.get(&key) {
            return Cell::Text(name.clone());
        }
        if st.names_asked.contains(&key) {
            return Cell::Unknown;
        }
        match self.shared.eng.names.ask(&self.shared, key) {
            Some(name) => {
                st.names.insert(key, name.clone());
                Cell::Text(name)
            }
            None => {
                st.names_asked.insert(key);
                Cell::Unknown
            }
        }
    }

    /// Has the names of a server read, once for a session, and this listing
    /// told when they are there: a `poll()` after that is a new generation.
    fn ask_people(&self, st: &mut State, people: &Arc<People>) {
        if st.closed || st.people_asked.contains(people) {
            return;
        }
        let me = Arc::downgrade(&self.shared);
        let tell = move || {
            if let Some(me) = me.upgrade() {
                me.names_ready.store(true, Ordering::Release);
                me.notify();
            }
        };
        if people.ask(&self.shared.eng, tell) {
            st.people_asked.push(people.clone());
        }
    }

    /// What the account that is logged in may do with the entry of row `i`,
    /// by its mode bits (`people.rs`). None: the entry is on no server, or it
    /// is not known, or not yet.
    pub fn rights(&self, i: usize) -> Option<Rights> {
        let mut st = lock(&self.shared.state);
        let it = st.front.item(i).cloned()?;
        let people = it.people.as_ref()?;
        self.ask_people(&mut st, people);
        people.rights(it.uid, it.gid, it.mode)
    }
}

impl Drop for Listing {
    fn drop(&mut self) {
        self.close();
    }
}

/// `stat.filemode(mode)` of Python: "-rw-r--r--".
pub fn filemode(mode: u32) -> String {
    let kind = match mode & 0o170000 {
        0o100000 => '-',
        0o040000 => 'd',
        0o120000 => 'l',
        0o060000 => 'b',
        0o020000 => 'c',
        0o010000 => 'p',
        0o140000 => 's',
        _ => '?',
    };
    let mut out = String::with_capacity(10);
    out.push(kind);
    let triple = |out: &mut String, r: u32, w: u32, x: u32, special: u32, on: char, off: char| {
        out.push(if mode & r != 0 { 'r' } else { '-' });
        out.push(if mode & w != 0 { 'w' } else { '-' });
        out.push(match (mode & x != 0, mode & special != 0) {
            (true, true) => on,
            (false, true) => off,
            (true, false) => 'x',
            (false, false) => '-',
        });
    };
    triple(&mut out, 0o400, 0o200, 0o100, 0o4000, 's', 'S');
    triple(&mut out, 0o040, 0o020, 0o010, 0o2000, 's', 'S');
    triple(&mut out, 0o004, 0o002, 0o001, 0o1000, 't', 'T');
    out
}

/// The letters of the Windows attributes that are set, out of `RHSATLCOE`:
/// read-only, hidden, system, archive, temporary, link or other reparse
/// point, compressed, offline, encrypted.
pub fn attribute_letters(attrs: u32) -> String {
    const LETTERS: &[(u32, char)] = &[
        (0x1, 'R'),
        (0x2, 'H'),
        (0x4, 'S'),
        (0x20, 'A'),
        (0x100, 'T'),
        (0x400, 'L'),
        (0x800, 'C'),
        (0x1000, 'O'),
        (0x4000, 'E'),
    ];
    LETTERS.iter().filter(|(bit, _)| attrs & bit != 0).map(|&(_, c)| c).collect()
}

#[cfg(test)]
mod tests;

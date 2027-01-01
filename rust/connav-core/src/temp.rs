//! Temp panels: ten numbered lists (`tmp:0` .. `tmp:9`) of entries that are
//! somewhere else. A panel holds locations and nothing of the files.
//!
//! Rows. A row stands for one location, and a location is in a panel once.
//! Its name in the listing is the name of the entry; when another row of
//! the panel has that name already, it gets a number before its extension
//! (`a <2>.txt`: no file on Windows can have such a name, and it is clear
//! what it means). The name of a row does not change while the row is
//! there, so it is what a caller hands back: `tmp:1/a <2>.txt` is the
//! location of the row, and what is below a folder in a panel is
//! `tmp:1/folder/x`. The extra column `origin` is the folder the entry is
//! in (`Caps::ORIGIN`).
//!
//! Everything goes to the real entry. A listing, `stat`, a reader and the
//! text of a link ask the provider the entry is of. A job gets the real
//! location in the place of each source in a panel before it starts
//! (`for_job`), so it copies, deletes, renames the entry itself. To take a
//! row out of the panel (`TempPanels::remove`) touches no file.
//!
//! Rows follow a job (`follow`). When a job that got a source through a
//! panel ends, also one that was stopped, the rows of that panel are what it
//! has left: an entry that was renamed has its row at the new location, one
//! that was deleted or moved has none, and the same goes for the rows of
//! what is below such a folder. A row keeps what the user said yes to;
//! its name is made again only when the entry's own name is another one now.
//! What failed or was left out keeps its row.
//!
//! Held rows. The locations of a panel may come from a file that was
//! written long ago, or by somebody else: nobody typed them now. So a
//! location that leads away from this machine (a share, a network drive or
//! mount, an sftp site, an archive on one of them, or anything behind a
//! link that leads there) is not looked up: its row has the flag `HELD`, no
//! size and no time, and every call for it is `network-link`, until the
//! user said yes to it (`confirm`) or it was added as something the user
//! picked (`add` with a yes). Whether a location is on this machine is read
//! from the tables of this machine (`local::Away`), and the way to one that
//! is, is gone as every listing goes it (`Provider::stat_checked`).
//!
//! A yes is two things, and a row stores both: that the location of the row
//! may be asked although it is on another machine itself (there is no link a
//! pair could name then), and the pairs of the links on the way to it that
//! may be passed (`allow.rs`). It is no yes to any other link: one that was
//! made anew with another text, or that nobody was asked about, is
//! `network-link` as everywhere, and the row is held again. Every call takes
//! pairs of its own besides (`Provider::stat_checked` and the others, the
//! option `away` of a job); they count for that call with those of the row.
//! A yes is for the row and as long as it is there; `rows`, whose locations
//! a caller saves, does not give the pairs, and `set` takes none. In a job
//! the pairs of a row count on the way to that source (or destination) and
//! below it, and not for the other sources. A row that is made from a row
//! of the same panel (`add` with a location of the panel, or of something
//! below a row) has the yes of that one. In another panel it has none: the
//! yes was given for a row of a panel, and there it is another row.
//!
//! A row without a yes gets one only through `confirm`. When it is added
//! somewhere as something the user picked, it comes without a yes all the
//! same, and `Added::waiting` names the row: what was picked then is a row,
//! and nobody knows whether the user saw where it leads. So a text out of a
//! file does not count as picked after it went through a second panel. A yes
//! that comes with `add` goes to real locations, and to rows that have one.
//!
//! A job is refused a row whose location is on another machine and has no
//! yes. To every other row it goes as it goes to every source: from open
//! folder to open folder, and not through a link that leads away without
//! its pair (`ops.rs`, "Links that lead away"). A look is no permit for
//! later: the way may be another one when the job gets there.
//!
//! What is gone. An entry that is not there any more is a row with the flag
//! `BROKEN` until `refresh` drops it. `refresh` keeps a row whose whole
//! drive is not there (a stick that was pulled out).
//!
//! Rounds. A look at every row of a panel may take long, so `refresh` can be
//! ended by its time and called again, and it goes on where it was: the
//! panel has the number of the round that is going on, and every row the
//! number of the last round it was looked at in. A call looks at the rows
//! that have another number, in their order. So nothing starts over when the
//! rows change between two calls: a row that came since belongs to the round
//! that is going on, one that went is no more to be looked at, and one that
//! got another location (`follow`) or a new yes is looked at again. The
//! round is done when no row is left, and the next call begins a new one
//! (`restart` begins one at once). A panel has one round, whoever calls: two
//! callers get on with the same one, `rest` is 0 in the call that ends it, and
//! `dropped` counts for the round and not for the caller. A row whose look does not end in the time
//! of several calls does not hold up the round: after `PATIENCE` it counts
//! as one whose drive is not there.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicU32, AtomicU8, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

use crate::allow::Allowed;
use crate::engine::Shared;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::local::{Away, LocalProvider};
use crate::location::Location;
use crate::people::People;
use crate::provider::{Caps, Control, Entry, Provider, Reader, Stat, BROKEN, DIR, HELD, NETWORK_LINK};
use crate::text::Text;

pub const SCHEME: &str = "tmp";
/// Panels, numbered from 0.
pub const PANELS: usize = 10;
/// Rows of one panel.
pub const MAX_ROWS: usize = 100_000;

/// How long `refresh` looks at one row, in one call or several, before it
/// goes on to the next.
const PATIENCE: Duration = Duration::from_secs(2);

/// The time the first row of a call has at the least.
const FIRST_LOOK: Duration = Duration::from_millis(50);

/// So many calls look at one row at the most, whatever their time is: each
/// gives it `FIRST_LOOK` at the least, and it has `PATIENCE` in all.
#[cfg(test)]
const MOST_CALLS: usize = (PATIENCE.as_millis() / FIRST_LOOK.as_millis()) as usize;
/// Rows that are gone are dropped so many at a time, and at the end of a
/// call.
const DROP_AT_ONCE: usize = 256;

/// What the last look at an entry found.
const UNSEEN: u8 = 0;
const HERE: u8 = 1;
const GONE: u8 = 2;
const HOLD: u8 = 3;

struct Item {
    location: Location,
    /// What the user said yes to: the location itself, and these links on
    /// the way to it (module text, "Held rows"). None: to nothing.
    yes: Mutex<Option<Allowed>>,
    seen: AtomicU8,
    /// How often `refresh` looked at it.
    #[cfg(test)]
    looks: AtomicU32,
    /// It answers no look (a drive that hangs): each waits for its time.
    #[cfg(test)]
    hangs: std::sync::atomic::AtomicBool,
    /// The round of `refresh` it was looked at in last (module text,
    /// "Rounds"). 0: in none.
    round: AtomicU32,
}

impl Item {
    fn new(location: Location, yes: Option<Allowed>, seen: u8) -> Item {
        Item {
            location,
            yes: Mutex::new(yes),
            seen: AtomicU8::new(seen),
            #[cfg(test)]
            looks: AtomicU32::new(0),
            #[cfg(test)]
            hangs: Default::default(),
            round: AtomicU32::new(0),
        }
    }

    fn confirmed(&self) -> bool {
        lock(&self.yes).is_some()
    }

    /// The links a call may pass that passes `away` itself. The error: the
    /// location is on another machine, and nobody said yes to it.
    fn way(&self, real: &Location, away: &Allowed, table: &mut Away) -> Result<Allowed> {
        match &*lock(&self.yes) {
            Some(yes) => Ok(yes.and(away)),
            None => match why_away(real, table) {
                Some(why) => Err(held(real, why)),
                None => Ok(away.clone()),
            },
        }
    }
}

struct Panel {
    /// The rows in the order they came, by name.
    rows: Vec<(Text, Arc<Item>)>,
    by_name: HashMap<Text, Arc<Item>>,
    /// The texts of the locations that are here.
    places: HashMap<Text, Arc<Item>>,
    /// The number the next row of a name gets that is taken.
    next: HashMap<Text, u64>,
    /// Grows with every change: a listing sees by it that it must read the
    /// panel again.
    changes: i128,
    /// The round of `refresh` that is going on or comes next, from 1.
    round: u32,
    /// Rows this round dropped.
    dropped: usize,
    /// The last round that ended (or was left for a new one), and the rows it
    /// dropped: for a call that is still in it.
    ended: (u32, usize),
    /// The row in hand when the time of a call was over, and how long it
    /// was looked at until then.
    slow: Option<(Arc<Item>, Duration)>,
}

impl Default for Panel {
    fn default() -> Panel {
        Panel {
            rows: Vec::new(),
            by_name: HashMap::new(),
            places: HashMap::new(),
            next: HashMap::new(),
            changes: 0,
            round: 1,
            dropped: 0,
            ended: (0, 0),
            slow: None,
        }
    }
}

/// The panels, as every part of the engine shares them (`Shared::temp`).
#[derive(Default)]
pub(crate) struct Panels {
    all: [Mutex<Panel>; PANELS],
}

/// One row, for a caller that wants to know what is behind it.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub name: Text,
    pub location: Location,
    /// The user said yes to it.
    pub confirmed: bool,
}

/// What `add` and `set` did.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Added {
    pub added: usize,
    /// Were in the panel already.
    pub known: usize,
    /// Cannot be in a panel: a drive or another root, a row of a panel that
    /// is not there, a text that is longer than a path can be
    /// (`Location::is_too_long`), or one more than `MAX_ROWS`.
    pub refused: usize,
    /// The rows of the panel (added or known) that were to get a yes and got
    /// none, because they were made from a row nobody said yes to: their
    /// names, in the order of the panel, for `confirm`.
    pub waiting: Vec<Text>,
}

/// What `refresh` found: in this round until now, not in one call.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Refreshed {
    /// Rows the panel has now.
    pub left: usize,
    /// Rows that went, because their entry is gone.
    pub dropped: usize,
    /// Rows that lead away and were not looked at.
    pub held: usize,
    /// Rows whose drive is not there, or did not answer in `PATIENCE`.
    pub absent: usize,
    /// Rows that are still to be looked at. 0: the round is done.
    pub rest: usize,
}

/// Why the location counts as one on another machine (`provider::reason`),
/// if it does: by its text and the tables of this machine. Links on the way
/// are not looked at.
fn why_away(loc: &Location, away: &mut Away) -> Option<&'static str> {
    if loc.is_local() {
        return away.why(&loc.path);
    }
    match loc.nested_parts() {
        Some((outer, _)) => why_away(&outer, away),
        None => Some(crate::provider::reason::SERVER),
    }
}

/// Why a link on the way to the location, or at its end, leads away from this
/// machine, if one does. For a location `why_away` says nothing of: asks the
/// disks of this machine, and nobody else.
fn why_led_away(loc: &Location) -> Option<&'static str> {
    if loc.is_local() {
        return crate::local::why_led_away(&loc.path);
    }
    why_led_away(&loc.nested_parts()?.0)
}

fn held(loc: &Location, why: &'static str) -> Error {
    let e = Error::new(Code::Other(NETWORK_LINK)).with_path(&loc.to_text());
    e.with_detail("the entry is on another machine and is not confirmed").with_reason(why)
}

/// The local root a location is under.
fn local_root(loc: &Location) -> Option<Location> {
    if loc.is_local() {
        return Some(loc.root());
    }
    local_root(&loc.nested_parts()?.0)
}

impl Panel {
    /// The rows that `round` dropped, for a call that was in it: another call
    /// may have ended it in the meantime.
    fn dropped_in(&self, round: u32) -> usize {
        if self.ended.0 == round { self.ended.1 } else { self.dropped }
    }

    fn free_name(&mut self, name: &Text) -> Text {
        if !self.by_name.contains_key(name) {
            return name.clone();
        }
        let b = name.as_bytes();
        let dot = b.iter().rposition(|c| *c == b'.').filter(|at| *at > 0).unwrap_or(b.len());
        // a number is not used twice, so that many rows of one name take no
        // longer than others; a name that looks like a number may be there
        let next = self.next.entry(name.clone()).or_insert(2);
        loop {
            let n = *next;
            *next += 1;
            let mut made = b[..dot].to_vec();
            made.extend_from_slice(format!(" <{n}>").as_bytes());
            made.extend_from_slice(&b[dot..]);
            let made = Text::from_generalized(&made).unwrap_or_default();
            if !self.by_name.contains_key(&made) {
                return made;
            }
        }
    }

    /// The row of the location, None when it was refused.
    fn add(&mut self, loc: Location, yes: Option<Allowed>, did: &mut Added) -> Option<Arc<Item>> {
        if loc.is_too_long() {
            did.refused += 1;
            return None;
        }
        let text = loc.to_text();
        if let Some(item) = self.places.get(&text) {
            if let Some(new) = yes {
                let mut yes = lock(&item.yes);
                *yes = Some(yes.as_ref().map_or(new.clone(), |old| old.and(&new)));
            }
            did.known += 1;
            return Some(item.clone());
        }
        let name = loc.name();
        if name.is_empty() || self.rows.len() >= MAX_ROWS {
            did.refused += 1;
            return None;
        }
        let name = self.free_name(&name);
        let item = Arc::new(Item::new(loc, yes, UNSEEN));
        self.by_name.insert(name.clone(), item.clone());
        self.places.insert(text, item.clone());
        self.rows.push((name, item.clone()));
        did.added += 1;
        Some(item)
    }

    /// Gives the rows in `new` another location, and takes those out that
    /// have none there (None).
    fn change(&mut self, mut new: HashMap<*const Item, Option<Location>>) {
        // a location is here once: an old row of a place that got another
        // entry goes
        let taken: HashSet<Text> = new.values().flatten().map(Location::to_text).collect();
        for (_, item) in &self.rows {
            if !new.contains_key(&Arc::as_ptr(item)) && taken.contains(&item.location.to_text()) {
                new.insert(Arc::as_ptr(item), None);
            }
        }
        // every name and place that gets free is free before one is given
        for (name, item) in &self.rows {
            let Some(to) = new.get(&Arc::as_ptr(item)) else { continue };
            self.places.remove(&item.location.to_text());
            if to.as_ref().is_none_or(|to| to.name() != item.location.name()) {
                self.by_name.remove(name);
            }
        }
        for (name, item) in std::mem::take(&mut self.rows) {
            let (name, item) = match new.remove(&Arc::as_ptr(&item)) {
                None => (name, item),
                Some(None) => continue,
                Some(Some(location)) => {
                    let own = location.name();
                    let name = if own == item.location.name() { name } else { self.free_name(&own) };
                    let yes = lock(&item.yes).clone();
                    let item = Arc::new(Item::new(location, yes, item.seen.load(Ordering::Acquire)));
                    self.by_name.insert(name.clone(), item.clone());
                    self.places.insert(item.location.to_text(), item.clone());
                    (name, item)
                }
            };
            self.rows.push((name, item));
        }
        self.changes += 1;
    }

    /// A call was ended while it looked at `item`, for the time `taken`.
    fn note_slow(&mut self, item: Arc<Item>, taken: Duration) {
        let before = self.slow.take().filter(|(slow, _)| Arc::ptr_eq(slow, &item));
        let taken = before.map_or(Duration::ZERO, |(_, before)| before) + taken;
        if taken < PATIENCE {
            self.slow = Some((item, taken));
        } else {
            item.seen.store(UNSEEN, Ordering::Release);
            item.round.store(self.round, Ordering::Release);
        }
    }

    fn next_round(&mut self) {
        self.ended = (self.round, self.dropped);
        // (0 is the number of a row that was in no round)
        self.round = self.round.checked_add(1).unwrap_or(1);
        self.dropped = 0;
        self.slow = None;
    }

    /// Takes the rows out that `refresh` found gone in `round`.
    fn drop_gone(&mut self, gone: &mut Vec<Arc<Item>>, round: u32) {
        let items: HashSet<*const Item> = gone.iter().map(Arc::as_ptr).collect();
        let dropped = if items.is_empty() { 0 } else { self.drop_rows(|_, item| items.contains(&Arc::as_ptr(item))) };
        gone.clear();
        if dropped > 0 {
            self.changes += 1;
            if self.round == round {
                self.dropped += dropped;
            }
        }
    }

    /// Takes the rows out that `goes` says yes to; how many went.
    fn drop_rows(&mut self, goes: impl Fn(&Text, &Arc<Item>) -> bool) -> usize {
        let before = self.rows.len();
        let (by_name, places) = (&mut self.by_name, &mut self.places);
        self.rows.retain(|(name, item)| {
            let gone = goes(name, item);
            if gone {
                by_name.remove(name);
                places.remove(&item.location.to_text());
            }
            !gone
        });
        before - self.rows.len()
    }
}

impl Panels {
    fn panel(&self, n: usize) -> Result<&Mutex<Panel>> {
        self.all.get(n).ok_or_else(|| Error::new(Code::InvalidArgument).with_detail("there are ten temp panels, 0 to 9"))
    }

    /// The panel a location of the scheme `tmp` is in, and for one that is
    /// not the panel itself the row and the location it stands for.
    fn find(&self, loc: &Location) -> Result<(usize, Option<(Arc<Item>, Location)>)> {
        let missing = || Error::new(Code::NotFound).with_path(&loc.to_text());
        let (head, rest) = loc.flat_parts().filter(|_| loc.scheme == SCHEME).ok_or_else(missing)?;
        let n = match head.as_bytes() {
            [digit @ b'0'..=b'9'] => (digit - b'0') as usize,
            _ => return Err(Error::new(Code::InvalidName).with_path(&loc.to_text()).with_detail("no temp panel")),
        };
        let mut steps = rest.as_bytes().split(|b| *b == b'/').filter(|s| !s.is_empty()).map(|s| Text::from_generalized(s).unwrap_or_default());
        let Some(name) = steps.next() else { return Ok((n, None)) };
        let item = lock(self.panel(n)?).by_name.get(&name).cloned().ok_or_else(missing)?;
        let mut real = item.location.clone();
        for step in steps {
            real = real.join(&step)?;
        }
        Ok((n, Some((item, real))))
    }
}

/// What a job got through temp panels.
#[derive(Clone, Debug, Default)]
pub(crate) struct Through {
    /// The links the job may pass on the way to each source, in the order
    /// of the sources: those of its option `away`, and for a row those the
    /// user said yes to with it (module text, "Held rows").
    pub sources: Vec<Allowed>,
    /// The same for the destination.
    pub destination: Allowed,
    /// The panels its sources are rows of.
    pub panels: Vec<usize>,
}

/// The location a job works on in the place of `loc`, a location of a temp
/// panel. What the job has to know of it goes into `through`; `source`: the
/// number it has among the sources of the job, None for the destination. No
/// file system is asked.
pub(crate) fn for_job(shared: &Shared, loc: &Location, source: Option<usize>, table: &mut Away, through: &mut Through) -> Result<Location> {
    let (n, Some((item, real))) = shared.temp.find(loc)? else {
        return Err(Error::new(Code::Unsupported).with_path(&loc.to_text()).with_detail("a temp panel is no folder"));
    };
    let way = match source {
        Some(at) => &mut through.sources[at],
        None => &mut through.destination,
    };
    *way = item.way(&real, way, table)?;
    if source.is_some() && !through.panels.contains(&n) {
        through.panels.push(n);
    }
    Ok(real)
}

/// What a job did to the entries it was given, by the texts of the
/// locations they had when it began.
#[derive(Debug, Default)]
pub(crate) struct Moved {
    /// The new name each one has in its folder.
    pub renamed: HashMap<Text, Text>,
    pub gone: HashSet<Text>,
}

impl Moved {
    /// Where the entry of `loc` is now. None: where it was. `Some(None)`:
    /// it is gone.
    fn now(&self, loc: &Location) -> Option<Option<Location>> {
        // the names from the last one up, each as it is now
        let mut names = Vec::new();
        let (mut at, mut other) = (loc.clone(), false);
        loop {
            let text = at.to_text();
            if self.gone.contains(&text) {
                return Some(None);
            }
            if at.is_root() {
                break;
            }
            let new = self.renamed.get(&text);
            other |= new.is_some();
            names.push(new.cloned().unwrap_or_else(|| at.name()));
            at = at.parent()?;
        }
        // (the file an archive is in may have another name, too)
        if let Some((outer, _)) = at.nested_parts() {
            if let Some(now) = self.now(&outer) {
                let Some(outer) = now else { return Some(None) };
                at = Location::nested(&at.scheme, &outer, &Text::new());
                other = true;
            }
        }
        if !other {
            return None;
        }
        for name in names.iter().rev() {
            at = at.join(name).ok()?;
        }
        Some(Some(at))
    }
}

/// The rows of `panels` after a job (module text, "Rows follow a job").
/// Asks no file system.
pub(crate) fn follow(shared: &Shared, panels: &[usize], moved: &Moved) {
    if moved.renamed.is_empty() && moved.gone.is_empty() {
        return;
    }
    for &n in panels {
        let Ok(panel) = shared.temp.panel(n) else { continue };
        // (worked out outside the lock: a panel may have many rows. The
        // items are kept until the end, so that no other row gets the
        // address of one)
        let rows = lock(panel).rows.clone();
        let new: HashMap<*const Item, Option<Location>> =
            rows.iter().filter_map(|(_, item)| Some((Arc::as_ptr(item), moved.now(&item.location)?))).collect();
        if !new.is_empty() {
            lock(panel).change(new);
        }
    }
}

/// The real locations of a row, or of all rows of a panel, each with the
/// links that may be passed on the way to it: `away` and its own. One on
/// another machine without a yes is its error.
pub(crate) fn real_places(shared: &Shared, loc: &Location, away: &Allowed) -> Result<Vec<Result<(Location, Allowed)>>> {
    let (n, one) = shared.temp.find(loc)?;
    let found: Vec<(Arc<Item>, Location)> = match one {
        Some(one) => vec![one],
        None => lock(shared.temp.panel(n)?).rows.iter().map(|(_, item)| (item.clone(), item.location.clone())).collect(),
    };
    let mut table = Away::new();
    Ok(found
        .into_iter()
        .map(|(item, real)| {
            let away = item.way(&real, away, &mut table)?;
            Ok((real, away))
        })
        .collect())
}

/// Looks at the entry of a row, and notes what was found. The entry has the
/// name it has in its folder. An error only when the call was stopped.
/// `away`: links the caller lets it pass, besides those of the row.
fn look(shared: &Arc<Shared>, item: &Item, away: &Allowed, table: &mut Away, ctl: &Control) -> Result<Entry> {
    let name = item.location.name();
    let bare = |flags: u32| Entry { name: name.clone(), flags, stat: None };
    let confirmed = item.confirmed();
    let note = |seen: u8| item.seen.store(seen, Ordering::Release);
    let Ok(away) = item.way(&item.location, away, table) else {
        note(HOLD);
        return Ok(bare(HELD));
    };
    let asked = shared.resolve(&item.location).and_then(|(provider, path)| provider.stat_checked(&path, false, &away, ctl));
    match asked {
        Ok(entry) => {
            note(HERE);
            Ok(entry)
        }
        Err(e) if ctl.is_cancelled() => Err(ctl.or(|| e)),
        Err(e) if e.code == Code::Other(NETWORK_LINK) => {
            note(HOLD);
            Ok(bare(HELD))
        }
        Err(e) if matches!(e.code, Code::NotFound | Code::NotADirectory) => {
            note(GONE);
            Ok(bare(BROKEN))
        }
        // it was not seen, and whether the way to it stays on this machine
        // is not known: the user decides
        Err(_) if !confirmed => {
            note(HOLD);
            Ok(bare(HELD))
        }
        // the user said yes: a job will say what is wrong
        Err(_) => {
            note(HERE);
            Ok(bare(0))
        }
    }
}

/// The temp panels of one engine.
pub struct TempPanels {
    shared: Arc<Shared>,
}

impl TempPanels {
    pub fn new(shared: &Arc<Shared>) -> TempPanels {
        TempPanels { shared: shared.clone() }
    }

    /// Adds locations at the end of panel `n`; asks no file system. A row
    /// of a temp panel stands for its real location, and hands on what the
    /// user said yes to with it within the same panel. `yes`: the user picked
    /// them just now, also those on another machine, and said yes to these
    /// links on the way to them; a row that has no yes gets none by that
    /// (module text, "Held rows").
    pub fn add(&self, n: usize, places: &[Location], yes: Option<&Allowed>) -> Result<Added> {
        let mut did = Added::default();
        // (outside the lock: a source may be a row of the same panel)
        let mut real: Vec<(Location, Option<Allowed>, bool)> = Vec::with_capacity(places.len());
        for loc in places {
            if loc.scheme != SCHEME {
                real.push((loc.clone(), yes.cloned(), false));
                continue;
            }
            match self.shared.temp.find(loc) {
                Ok((from, Some((item, place)))) => {
                    let own = lock(&item.yes).clone();
                    let waits = own.is_none() && yes.is_some();
                    let yes = match (own, yes) {
                        (None, _) => None,
                        (Some(own), new) if from == n => Some(new.map_or(own.clone(), |new| own.and(new))),
                        (Some(_), new) => new.cloned(),
                    };
                    real.push((place, yes, waits));
                }
                _ => did.refused += 1,
            }
        }
        let mut panel = lock(self.shared.temp.panel(n)?);
        let mut waiting = HashSet::new();
        for (loc, yes, waits) in real {
            let item = panel.add(loc, yes, &mut did);
            if let Some(item) = item.filter(|item| waits && !item.confirmed()) {
                waiting.insert(Arc::as_ptr(&item));
            }
        }
        if !waiting.is_empty() {
            did.waiting = panel.rows.iter().filter(|(_, item)| waiting.contains(&Arc::as_ptr(item)) && !item.confirmed()).map(|(name, _)| name.clone()).collect();
        }
        panel.changes += 1;
        Ok(did)
    }

    /// Gives panel `n` these locations and no others, for a caller that
    /// kept them somewhere. Nobody said yes to any of them.
    pub fn set(&self, n: usize, places: &[Location]) -> Result<Added> {
        {
            let mut panel = lock(self.shared.temp.panel(n)?);
            let changes = panel.changes + 1;
            *panel = Panel { changes, ..Panel::default() };
        }
        self.add(n, places, None)
    }

    /// Takes the rows called `names` out of panel `n`; how many there were.
    /// The files stay.
    pub fn remove(&self, n: usize, names: &[Text]) -> Result<usize> {
        let mut panel = lock(self.shared.temp.panel(n)?);
        let names: std::collections::HashSet<&Text> = names.iter().collect();
        let gone = panel.drop_rows(|name, _| names.contains(name));
        panel.changes += 1;
        Ok(gone)
    }

    /// The location `loc`, a row of a panel or something below one, stands
    /// for, and whether the user said yes to the row. Asks no file system,
    /// and says nothing of where the location leads.
    pub fn real(&self, loc: &Location) -> Result<(Location, bool)> {
        match self.shared.temp.find(loc)?.1 {
            Some((item, real)) => Ok((real, item.confirmed())),
            None => Err(Error::new(Code::InvalidArgument).with_path(&loc.to_text()).with_detail("a temp panel is no entry")),
        }
    }

    /// The place `loc` stands for, and the links that may be passed on the
    /// way to it: `loc` itself and `away`, or for a row of a panel and what
    /// is below one its real place with the links of the row too. A row on
    /// another machine without a yes is its error, a panel itself is no
    /// entry.
    pub(crate) fn place(&self, loc: &Location, away: &Allowed) -> Result<(Location, Allowed)> {
        if loc.scheme != SCHEME {
            return Ok((loc.clone(), away.clone()));
        }
        match self.shared.temp.find(loc)?.1 {
            Some((item, real)) => {
                let away = item.way(&real, away, &mut Away::new())?;
                Ok((real, away))
            }
            None => Err(Error::new(Code::InvalidArgument).with_path(&loc.to_text()).with_detail("a temp panel is no entry")),
        }
    }

    /// See `Engine::away_reason`. A panel itself is on this machine.
    pub(crate) fn away_reason(&self, loc: &Location, links: bool) -> Result<Option<&'static str>> {
        let real = match loc.scheme == SCHEME {
            true => match self.shared.temp.find(loc)?.1 {
                Some((_, real)) => real,
                None => return Ok(None),
            },
            false => loc.clone(),
        };
        Ok(why_away(&real, &mut Away::new()).or_else(|| if links { why_led_away(&real) } else { None }))
    }

    /// The rows of panel `n` in the order they came.
    pub fn rows(&self, n: usize) -> Result<Vec<Row>> {
        let panel = lock(self.shared.temp.panel(n)?);
        let row = |(name, item): &(Text, Arc<Item>)| Row {
            name: name.clone(),
            location: item.location.clone(),
            confirmed: item.confirmed(),
        };
        Ok(panel.rows.iter().map(row).collect())
    }

    /// The user said yes to the rows called `names`, also to one that is on
    /// another machine itself, and to the links `away` on the way to them,
    /// in the place of what they had. How many there are.
    pub fn confirm(&self, n: usize, names: &[Text], away: &Allowed) -> Result<usize> {
        let mut panel = lock(self.shared.temp.panel(n)?);
        let mut count = 0;
        for name in names {
            if let Some(item) = panel.by_name.get(name) {
                *lock(&item.yes) = Some(away.clone());
                item.round.store(0, Ordering::Release);
                count += 1;
            }
        }
        panel.changes += 1;
        Ok(count)
    }

    /// Looks at the entries of panel `n` and drops the rows whose entry is
    /// gone. Blocks while the providers answer. When `ctl` ends it, that is
    /// no error: `rest` says that the round is not done, and the next call
    /// goes on with it (module text, "Rounds"). The first row has
    /// `FIRST_LOOK` at the least, whatever the time of `ctl` is, so calls
    /// with any time come to an end; only a cancel stops before it. A call
    /// without time ends one row when that answers in `FIRST_LOOK`; one that
    /// never does has had `PATIENCE` after 40 calls (2 s in calls of 50 ms at
    /// the least) and counts as one whose drive is not there. So a loop of
    /// calls without time over n rows ends after 40 n of them at the most.
    /// `restart`: begins a round, also when one is not done.
    pub fn refresh(&self, n: usize, restart: bool, ctl: &Control) -> Result<Refreshed> {
        let panel = self.shared.temp.panel(n)?;
        let (round, items) = {
            let mut panel = lock(panel);
            if restart {
                panel.next_round();
            }
            let round = panel.round;
            let open = panel.rows.iter().map(|(_, item)| item).filter(|item| item.round.load(Ordering::Acquire) != round);
            (round, open.cloned().collect::<Vec<_>>())
        };
        let mut away = Away::new();
        let mut roots: HashMap<Text, bool> = HashMap::new();
        let mut gone: Vec<Arc<Item>> = Vec::new();
        // (a call without time gets one row further all the same)
        let first = ctl.at_least(FIRST_LOOK);
        for (i, item) in items.into_iter().enumerate() {
            let ctl = if i == 0 { &first } else { ctl };
            if ctl.check().is_err() {
                break;
            }
            let began = Instant::now();
            let Some(there) = self.is_there(&item, &mut away, &mut roots, ctl) else {
                // (the time was over before the entry had answered)
                lock(panel).note_slow(item, began.elapsed());
                break;
            };
            item.round.store(round, Ordering::Release);
            if !there {
                gone.push(item);
                if gone.len() >= DROP_AT_ONCE {
                    lock(panel).drop_gone(&mut gone, round);
                }
            }
        }
        let mut panel = lock(panel);
        panel.drop_gone(&mut gone, round);
        let mut did = Refreshed { left: panel.rows.len(), dropped: panel.dropped_in(round), ..Refreshed::default() };
        for (_, item) in &panel.rows {
            match item.seen.load(Ordering::Acquire) {
                _ if item.round.load(Ordering::Acquire) != round => did.rest += 1,
                HOLD => did.held += 1,
                GONE | UNSEEN => did.absent += 1,
                _ => {}
            }
        }
        if did.rest == 0 && panel.round == round {
            panel.next_round();
            panel.changes += 1;
        }
        Ok(did)
    }

    /// Looks at the entry of a row for `refresh`: false when it is gone (and
    /// its drive is there), None when `ctl` ended the look.
    fn is_there(&self, item: &Item, away: &mut Away, roots: &mut HashMap<Text, bool>, ctl: &Control) -> Option<bool> {
        #[cfg(test)]
        item.looks.fetch_add(1, Ordering::Relaxed);
        #[cfg(test)]
        while item.hangs.load(Ordering::Relaxed) {
            if ctl.is_cancelled() {
                return None;
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        look(&self.shared, item, &Allowed::none(), away, ctl).ok()?;
        if item.seen.load(Ordering::Acquire) != GONE {
            return Some(true);
        }
        let Some(root) = local_root(&item.location) else { return Some(false) };
        let key = root.to_text();
        if let Some(there) = roots.get(&key) {
            return Some(!there);
        }
        // the root of what was just looked at is no new place
        let there = self.shared.resolve(&root).and_then(|(p, path)| p.stat_checked(&path, false, &Allowed::none(), ctl)).is_ok();
        if !there && ctl.is_cancelled() {
            return None;
        }
        roots.insert(key, there);
        Some(!there)
    }
}

/// Registers the `tmp` provider.
pub fn install(shared: &Arc<Shared>) {
    // (weak: the engine holds its providers)
    shared.register(Arc::new(TempProvider { shared: Arc::downgrade(shared), local: LocalProvider::new() }));
}

struct TempProvider {
    shared: Weak<Shared>,
    local: LocalProvider,
}

/// Who answers for a location in a panel.
struct Real {
    provider: Arc<dyn Provider>,
    location: Location,
    /// The links that may be passed on the way to it.
    away: Allowed,
}

impl TempProvider {
    fn shared(&self) -> Result<Arc<Shared>> {
        self.shared.upgrade().ok_or_else(|| Error::new(Code::Closed))
    }

    fn find(&self, path: &Text) -> Result<(Arc<Shared>, usize, Option<(Arc<Item>, Location)>)> {
        let shared = self.shared()?;
        let (n, item) = shared.temp.find(&Location { scheme: SCHEME.to_string(), path: path.clone() })?;
        Ok((shared, n, item))
    }

    /// None: the path is a panel itself.
    fn real(&self, path: &Text, away: &Allowed) -> Result<Option<Real>> {
        let (shared, _, Some((item, location))) = self.find(path)? else { return Ok(None) };
        let away = item.way(&location, away, &mut Away::new())?;
        let (provider, _) = shared.resolve(&location)?;
        Ok(Some(Real { provider, location, away }))
    }

    fn entry(&self, path: &Text) -> Error {
        Error::new(Code::IsADirectory).with_path(path)
    }
}

impl Provider for TempProvider {
    fn scheme(&self) -> &str {
        SCHEME
    }

    /// Mostly the entries are those of this machine, and what is done to
    /// them is done where they are; nothing can be made in a panel.
    fn caps(&self) -> Caps {
        let kept = Caps::READ | Caps::DELETE | Caps::RENAME | Caps::MODE | Caps::OWNER | Caps::TIMES | Caps::WIN_ATTRS | Caps::BIRTH_TIME | Caps::RANDOM_READ | Caps::CASE_BLIND;
        Caps(self.local.caps().0 & kept | Caps::WATCH | Caps::ORIGIN)
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list_checked(path, &Allowed::none(), ctl, sink)
    }

    fn list_checked(&self, path: &Text, away: &Allowed, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        if let Some(real) = self.real(path, away)? {
            return real.provider.list_checked(&real.location.path, &real.away, ctl, sink);
        }
        let (shared, n, _) = self.find(path)?;
        let rows = lock(shared.temp.panel(n)?).rows.clone();
        let mut table = Away::new();
        for (name, item) in rows {
            ctl.check()?;
            sink(Entry { name, ..look(&shared, &item, away, &mut table, ctl)? })?;
        }
        Ok(())
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        self.stat_checked(path, follow, &Allowed::none(), ctl)
    }

    fn stat_checked(&self, path: &Text, follow: bool, away: &Allowed, ctl: &Control) -> Result<Entry> {
        let Some(real) = self.real(path, away)? else {
            return Ok(Entry { name: Text::new(), flags: DIR, stat: Some(Stat::default()) });
        };
        let entry = real.provider.stat_checked(&real.location.path, follow, &real.away, ctl)?;
        let name = Location { scheme: SCHEME.to_string(), path: path.clone() }.name();
        Ok(Entry { name, ..entry })
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_read_checked(path, &Allowed::none(), ctl)
    }

    fn open_read_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        let real = self.real(path, away)?.ok_or_else(|| self.entry(path))?;
        real.provider.open_read_checked(&real.location.path, &real.away, ctl)
    }

    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_view_checked(path, &Allowed::none(), ctl)
    }

    fn open_view_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        let real = self.real(path, away)?.ok_or_else(|| self.entry(path))?;
        real.provider.open_view_checked(&real.location.path, &real.away, ctl)
    }

    fn read_link(&self, path: &Text, ctl: &Control) -> Result<Text> {
        self.read_link_checked(path, &Allowed::none(), ctl)
    }

    fn read_link_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Text> {
        let real = self.real(path, away)?.ok_or_else(|| self.entry(path))?;
        real.provider.read_link_checked(&real.location.path, &real.away, ctl)
    }

    fn watch_time(&self, path: &Text, ctl: &Control) -> Option<i128> {
        self.watch_time_checked(path, &Allowed::none(), ctl)
    }

    /// A panel's number of changes: it is no time, and moves like one.
    fn watch_time_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Option<i128> {
        match self.real(path, away).ok()? {
            Some(real) => real.provider.watch_time_checked(&real.location.path, &real.away, ctl),
            None => {
                let (shared, n, _) = self.find(path).ok()?;
                let panel = lock(shared.temp.panel(n).ok()?);
                Some(panel.changes)
            }
        }
    }

    fn owner_name(&self, id: u32, group: bool) -> Option<Text> {
        self.local.owner_name(id, group)
    }

    fn people(&self, path: &Text) -> Option<Arc<People>> {
        let (shared, _, found) = self.find(path).ok()?;
        let (provider, path) = shared.resolve(&found?.1).ok()?;
        provider.people(&path)
    }

    fn origin(&self, path: &Text, name: &Text) -> Option<Text> {
        let (_, _, item) = self.find(&self.join(path, name)).ok()?;
        Some(item?.1.parent()?.to_text())
    }
}

#[cfg(test)]
mod tests;

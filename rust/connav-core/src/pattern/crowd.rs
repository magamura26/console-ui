//! Patterns whose matches may be at many places at the same time.
//!
//! A matcher holds a set of places in the pattern: those a match that began
//! somewhere before may be at by now. For `x.{0,300}y` that can be three
//! hundred, one for each `x` among the last three hundred characters.
//! Mostly that costs nothing, because a matcher remembers the sets it has
//! seen (up to so many bytes of them) and goes from one to the next in one
//! step for a byte. A pattern that has more sets than that, and a text that
//! goes from one to another all the time, make it work out each set anew,
//! place by place. Then the size of the sets is the speed.
//!
//! The matcher of the library is slow at that: measured here, some 15 ns
//! for a place. So a pattern whose sets can be large has a matcher of its
//! own, `Crowd`: first the sets that are remembered (the lazy DFA of the
//! library), and when they are too many for a text, a walk over the places
//! with tables that are made once. It gives what the library gives; the test
//! `the_same_matches_as_the_library` compares them.
//!
//! What is slow with that too is refused: a pattern with more than
//! `MOST_WORK` steps for one byte, unless all its sets are few enough to be
//! remembered.
//!
//! * `most_work` looks for a text that makes the sets large: the shortest
//!   ways into the pattern, each of them again and again (a match that
//!   begins as often as it can), and a text that takes at each step the
//!   byte that leaves most. This is a trial and no proof; it is checked by
//!   `the_slowest_pattern_that_is_taken`, which measures patterns at the
//!   bound and made-up ones. A larger count in the same place of a pattern
//!   is not taken where a smaller one is refused (`a_larger_count`), as far
//!   as the text it takes repeats nothing longer than `WAY_LEN`.
//! * `few_sets` walks through all the sets the pattern has, until they are
//!   more than can be remembered. `[^,]{400},` has large sets and few of
//!   them.
//!
//! Both count steps and look at no clock, so a pattern is taken or refused
//! by what it is, whatever else the machine does.
//!
//! What that promises: the memory is bounded, a search can be cancelled at
//! any moment (between two pieces of a text, `find/scan.rs`), and what is
//! hopeless is refused. It promises no speed. The slowest pattern that is
//! taken and was measured did 0.15 MiB a second, in one run on one machine (on
//! another, or in another run, it may be half of that or some times as much):
//! a word of 66 letters, longer than any way that is tried,
//! `[a-z0-9]{0,10937}!` behind it, without regard to case, on that word again
//! and again. This is the one place that says how slow a search may be; the
//! test `the_slowest_pattern_that_is_taken` measures it.

use std::collections::{HashSet, VecDeque};
use std::sync::{Mutex, OnceLock, PoisonError};

use regex_automata::hybrid;
use regex_automata::nfa::thompson::{State, NFA};
use regex_automata::util::look::Look;
use regex_automata::util::prefilter::Prefilter;
use regex_automata::util::primitives::StateID;
use regex_automata::{Input, Match, MatchErrorKind, MatchKind};

/// Steps for one byte beyond which a pattern has a matcher of its own.
const SMALL_WORK: usize = 24;
/// Steps for one byte beyond which a pattern is refused. The module text says
/// how slow a pattern that is taken may be.
pub const MOST_WORK: usize = 512;
/// Entries of the lists of `Doors`, all together.
const MAX_LISTS: usize = 1 << 21;
/// Entries of `Crowd::leads`.
const MAX_LEADS: usize = 9 << 20;
/// Kinds of borders a pattern may ask for (`^`, `$` and those of words).
const MAX_LOOKS: usize = 8;
/// Bytes the sets may take up when all of them are to be remembered, and
/// how many the matcher then has for them, for each direction. (What it
/// keeps for a set is only estimated here.)
const SETS_KEPT: usize = 10 << 20;
const SETS_ROOM: usize = 16 << 20;
/// Steps `few_sets` takes before it gives up.
const SETS_WORK: usize = 40_000_000;
/// Bytes that are walked after a text had too many sets, at first and at
/// most: to find that out costs as much as some thousand bytes of the walk.
const PAUSE: usize = 256 << 10;
const MAX_PAUSE: usize = 16 << 20;
/// Ways into the pattern that are tried: the shortest, some of all, and the
/// longest. (A way that goes through a word and one place more is among the
/// longest, however many words there are to choose from.)
const SHORT_WAYS: usize = 24;
const SOME_WAYS: usize = 12;
const LONG_WAYS: usize = 12;
/// The longest way, and how many are looked for.
const WAY_LEN: usize = 64;
const MOST_WAYS: usize = 4096;
/// The longest text of the trial: a way so many times. Each time may bring
/// one place more, and a place is a step or two, so this is enough to come to
/// `MOST_WORK` from any way that goes on bringing places. A shorter text
/// would let a pattern with a large count pass where one with a smaller
/// count is refused.
const TIMES: usize = MOST_WORK + 8;
/// The same for the text that takes the byte that leaves most.
const TEXT_LEN: usize = 6000;

/// A place that waits for a byte, by its number in `Crowd::waits`, and where
/// the match that is there began, counted from where the search began. (A
/// search is over a piece of a file, never over 4 GiB: `find/scan.rs`.)
type Place = (u32, u32);

/// Where one can be without reading another byte, for each door.
#[derive(Debug)]
struct Doors {
    /// Which part of `list` belongs to a door, and whether a match ends
    /// there. The places are in the order the matcher prefers them; those
    /// behind a match are left out.
    of: Vec<(u32, u32, bool)>,
    list: Vec<u32>,
}

/// The places of a pattern. A door is a state a byte leads to, or the one a
/// match begins with (door 0).
#[derive(Debug)]
pub struct Crowd {
    nfa: NFA,
    /// The borders the pattern asks for: which of them hold is one bit each
    /// (a view).
    looks: Vec<Look>,
    /// For each byte, its kind.
    kind: Vec<u8>,
    kinds: usize,
    /// The states that wait for a byte.
    waits: Vec<StateID>,
    /// For each place and each kind of byte: the door it leads to, or
    /// `NO_DOOR`.
    leads: Vec<u32>,
    doors: Vec<StateID>,
    /// For each view, made when it is needed.
    open: Vec<OnceLock<Doors>>,
    /// The bytes a match can begin with.
    begins: [bool; 256],
    sets: Option<hybrid::regex::Regex>,
    memory: Mutex<Option<Memory>>,
}

const NO_DOOR: u32 = u32::MAX;

#[derive(Debug)]
struct Memory {
    sets: Option<hybrid::regex::Cache>,
    /// The sets were too many: bytes that are walked before they are tried
    /// again, and how many it will be the next time.
    pause: usize,
    next_pause: usize,
    walk: Walk,
}

/// The places a walk is at, in the order they are preferred.
#[derive(Debug, Default)]
struct Walk {
    now: Vec<Place>,
    next: Vec<Place>,
    /// Which round saw a place last.
    seen: Vec<u32>,
    round: u32,
}

/// What a pattern is, for a search in files.
pub enum Kind {
    /// The matcher of the library is quick enough on any text.
    Small,
    Crowded(Box<Crowd>),
    /// Some text makes it slow.
    Slow,
}

/// What is `nfa`? `reverse`: the same pattern backwards; `begin`: what a
/// match begins with, where that is known. `walk`: go through all the sets
/// of places when the trial says that they are large (`few_sets`).
pub fn look_at(nfa: NFA, walk: bool, reverse: impl FnOnce() -> Option<NFA>, begin: impl FnOnce() -> Option<Prefilter>) -> Kind {
    if nfa.states().len() <= SMALL_WORK {
        return Kind::Small;
    }
    let Some(mut crowd) = Crowd::new(nfa) else { return Kind::Slow };
    let work = crowd.most_work(MOST_WORK);
    if work <= SMALL_WORK {
        return Kind::Small;
    }
    if crowd.nfa.has_empty() {
        // (a match that takes nothing between the bytes of a character is
        // the library's matter; there is one place where such a match can
        // begin, and so these are few)
        return if work <= 2 * SMALL_WORK { Kind::Small } else { Kind::Slow };
    }
    let few = work > MOST_WORK;
    if few && !(walk && crowd.few_sets()) {
        return Kind::Slow;
    }
    crowd.sets = reverse().and_then(|reverse| {
        let config = hybrid::dfa::Config::new().match_kind(MatchKind::LeftmostFirst).unicode_word_boundary(true);
        let config = if few {
            // all of them are remembered, or this would be the slow way
            config.cache_capacity(SETS_ROOM)
        } else {
            config.cache_capacity(super::CACHE_LIMIT).minimum_cache_clear_count(Some(3)).minimum_bytes_per_state(Some(10))
        };
        let begin = begin();
        let forward = config.clone().specialize_start_states(begin.is_some()).prefilter(begin);
        let backward = config.prefilter(None).specialize_start_states(false).match_kind(MatchKind::All);
        let build = |config, nfa| hybrid::dfa::Builder::new().configure(config).build_from_nfa(nfa).ok();
        Some(hybrid::regex::Builder::new().build_from_dfas(build(forward, crowd.nfa.clone())?, build(backward, reverse)?))
    });
    if few && crowd.sets.is_none() {
        return Kind::Slow;
    }
    Kind::Crowded(Box::new(crowd))
}

/// Where the state `id` leads with `byte`.
fn after(nfa: &NFA, id: StateID, byte: u8) -> Option<StateID> {
    match nfa.state(id) {
        State::ByteRange { trans } => trans.matches_byte(byte).then_some(trans.next),
        State::Sparse(t) => t.matches_byte(byte),
        State::Dense(t) => t.matches_byte(byte),
        _ => None,
    }
}

impl Crowd {
    /// None: the tables would be too large, or the pattern asks for too many
    /// kinds of borders.
    fn new(nfa: NFA) -> Option<Crowd> {
        let looks: Vec<Look> = nfa.look_set_any().iter().collect();
        if looks.len() > MAX_LOOKS {
            return None;
        }
        let classes = nfa.byte_classes();
        let kind: Vec<u8> = (0..=255).map(|b| classes.get(b)).collect();
        // (one more kind: the end of the text)
        let kinds = classes.alphabet_len();
        let mut number = vec![NO_DOOR; nfa.states().len()];
        let mut waits = Vec::new();
        for (i, state) in nfa.states().iter().enumerate() {
            if matches!(state, State::ByteRange { .. } | State::Sparse(_) | State::Dense(_)) {
                number[i] = waits.len() as u32;
                waits.push(StateID::must(i));
            }
        }
        if waits.len().saturating_mul(kinds) > MAX_LEADS {
            return None;
        }
        let mut sample = vec![0u8; kinds];
        for b in (0..=255u8).rev() {
            sample[kind[b as usize] as usize] = b;
        }
        let mut doors = vec![nfa.start_anchored()];
        let mut door_of = vec![NO_DOOR; nfa.states().len()];
        door_of[doors[0].as_usize()] = 0;
        let mut leads = vec![NO_DOOR; waits.len() * kinds];
        for (place, id) in waits.iter().enumerate() {
            for (k, b) in sample.iter().enumerate().filter(|(k, b)| kind[**b as usize] as usize == *k) {
                let Some(to) = after(&nfa, *id, *b) else { continue };
                let door = &mut door_of[to.as_usize()];
                if *door == NO_DOOR {
                    *door = doors.len() as u32;
                    doors.push(to);
                }
                leads[place * kinds + k] = *door;
            }
        }
        let mut crowd = Crowd {
            open: (0..1usize << looks.len()).map(|_| OnceLock::new()).collect(),
            nfa,
            looks,
            kind,
            kinds,
            waits,
            leads,
            doors,
            begins: [false; 256],
            sets: None,
            memory: Mutex::new(None),
        };
        // no view has longer lists than the one where every border holds and
        // a match cuts nothing off
        let widest = crowd.lists(crowd.open.len() - 1, false, MAX_LISTS)?;
        let (from, to, _) = widest.of[0];
        for b in 0..=255u8 {
            crowd.begins[b as usize] = widest.list[from as usize..to as usize].iter().any(|p| crowd.lead(*p, b) != NO_DOOR);
        }
        Some(crowd)
    }

    fn lead(&self, place: u32, byte: u8) -> u32 {
        self.leads[place as usize * self.kinds + self.kind[byte as usize] as usize]
    }

    /// Where each door leads when the borders of `view` hold. None: that is
    /// more than `most`.
    fn lists(&self, view: usize, cut: bool, most: usize) -> Option<Doors> {
        let mut out = Doors { of: Vec::with_capacity(self.doors.len()), list: Vec::new() };
        let mut seen = vec![u32::MAX; self.nfa.states().len()];
        let mut stack = Vec::new();
        let mut looked = 0usize;
        for (door, first) in self.doors.iter().enumerate() {
            let from = out.list.len();
            let mut ends = false;
            stack.clear();
            stack.push(*first);
            while let Some(id) = stack.pop() {
                if std::mem::replace(&mut seen[id.as_usize()], door as u32) == door as u32 {
                    continue;
                }
                looked += 1;
                match self.nfa.state(id) {
                    // (`waits` is in the order of the states)
                    State::ByteRange { .. } | State::Sparse(_) | State::Dense(_) => {
                        out.list.push(self.waits.binary_search(&id).unwrap_or_default() as u32);
                    }
                    State::Look { look, next } => {
                        if self.looks.iter().position(|l| l == look).is_some_and(|n| view >> n & 1 == 1) {
                            stack.push(*next);
                        }
                    }
                    State::Union { alternates } => stack.extend(alternates.iter().rev()),
                    State::BinaryUnion { alt1, alt2 } => stack.extend([*alt2, *alt1]),
                    State::Capture { next, .. } => stack.push(*next),
                    State::Fail => {}
                    State::Match { .. } => {
                        ends = true;
                        if cut {
                            break;
                        }
                    }
                }
            }
            if out.list.len() > most || looked > most.saturating_mul(4) {
                return None;
            }
            out.of.push((from as u32, out.list.len() as u32, ends));
        }
        Some(out)
    }

    /// The doors as they are between `text[at - 1]` and `text[at]`.
    fn doors_at(&self, text: &[u8], at: usize) -> &Doors {
        let holds = |look: &Look| self.nfa.look_matcher().matches(*look, text, at);
        let view = self.looks.iter().enumerate().fold(0, |view, (n, look)| view | (holds(look) as usize) << n);
        self.doors_of(view)
    }

    fn doors_of(&self, view: usize) -> &Doors {
        self.open[view].get_or_init(|| self.lists(view, true, usize::MAX).unwrap_or(Doors { of: Vec::new(), list: Vec::new() }))
    }

    /// The first match between `from` and `to`, as the library has it.
    pub fn find_in(&self, text: &[u8], from: usize, to: usize) -> Option<Match> {
        let mut held = self.memory.lock().unwrap_or_else(PoisonError::into_inner);
        let memory = held.get_or_insert_with(|| Memory { sets: self.sets.as_ref().map(|s| s.create_cache()), pause: 0, next_pause: PAUSE, walk: Walk::new(self) });
        if memory.pause > 0 {
            memory.pause = memory.pause.saturating_sub(to - from);
        } else if let (Some(sets), Some(cache)) = (&self.sets, &mut memory.sets) {
            match sets.try_search(cache, &Input::new(text).span(from..to)) {
                Ok(found) => {
                    memory.next_pause = PAUSE.max(memory.next_pause.saturating_sub(to - from));
                    return found;
                }
                Err(e) => {
                    // too many sets for this text, or a letter that is no
                    // ASCII and a border of a word: the next text may be
                    // easier
                    sets.reset_cache(cache);
                    if matches!(e.kind(), MatchErrorKind::GaveUp { .. }) {
                        memory.pause = memory.next_pause;
                        memory.next_pause = MAX_PAUSE.min(2 * memory.next_pause);
                    }
                }
            }
        }
        self.walk(&mut memory.walk, text, from, to)
    }

    fn walk(&self, walk: &mut Walk, text: &[u8], from: usize, to: usize) -> Option<Match> {
        if u32::try_from(to - from).is_err() {
            return None;
        }
        let mut best: Option<(u32, usize)> = None;
        walk.now.clear();
        let mut at = from;
        loop {
            if walk.now.is_empty() {
                if best.is_some() {
                    break;
                }
                at += text[at..to].iter().position(|b| self.begins[*b as usize])?;
                walk.turn();
            }
            // (`next` is empty here)
            if best.is_none() {
                std::mem::swap(&mut walk.now, &mut walk.next);
                let ends = walk.enter(self.doors_at(text, at), 0, (at - from) as u32);
                std::mem::swap(&mut walk.now, &mut walk.next);
                debug_assert!(!ends, "a pattern that takes nothing");
            }
            if at == to {
                break;
            }
            if let Some(began) = walk.step(self, self.doors_at(text, at + 1), text[at]) {
                best = Some((began, at + 1));
            }
            at += 1;
        }
        best.map(|(began, to)| Match::must(0, from + began as usize..to))
    }
}

impl Walk {
    fn new(crowd: &Crowd) -> Walk {
        Walk { seen: vec![0; crowd.waits.len()], ..Walk::default() }
    }

    fn turn(&mut self) {
        if self.round == u32::MAX {
            self.seen.fill(0);
            self.round = 0;
        }
        self.round += 1;
    }

    /// Adds the places behind `door` to `next`, for a match that began at
    /// `began`. True: it ends here, and nothing that comes after counts.
    fn enter(&mut self, doors: &Doors, door: u32, began: u32) -> bool {
        enter(&mut self.next, &mut self.seen, self.round, doors, door, began)
    }

    /// Goes on with `byte`; `doors`: as they are behind it. Where the match
    /// began that ends there.
    fn step(&mut self, crowd: &Crowd, doors: &Doors, byte: u8) -> Option<u32> {
        self.turn();
        self.next.clear();
        let kind = crowd.kind[byte as usize] as usize;
        let mut found = None;
        for (place, began) in &self.now {
            let door = crowd.leads[*place as usize * crowd.kinds + kind];
            if door != NO_DOOR && enter(&mut self.next, &mut self.seen, self.round, doors, door, *began) {
                found = Some(*began);
                break;
            }
        }
        std::mem::swap(&mut self.now, &mut self.next);
        self.next.clear();
        found
    }

    /// What `step` would do for `byte`: the places, and those they lead to.
    fn work(&self, crowd: &Crowd, doors: &Doors, byte: u8) -> usize {
        let kind = crowd.kind[byte as usize] as usize;
        let mut work = self.now.len();
        for (place, _) in &self.now {
            let door = crowd.leads[*place as usize * crowd.kinds + kind];
            if door != NO_DOOR {
                let (from, to, ends) = doors.of[door as usize];
                work += (to - from) as usize;
                if ends {
                    break;
                }
            }
        }
        work
    }
}

/// See `Walk::enter`.
#[inline(always)]
fn enter(next: &mut Vec<Place>, seen: &mut [u32], round: u32, doors: &Doors, door: u32, began: u32) -> bool {
    let (from, to, ends) = doors.of[door as usize];
    for place in &doors.list[from as usize..to as usize] {
        let seen = &mut seen[*place as usize];
        if *seen != round {
            *seen = round;
            next.push((*place, began));
        }
    }
    ends
}

/// The trial.
impl Crowd {
    /// One byte of each kind the pattern tells apart, letters first: they
    /// stand for their kind when they can. (The ends of lines are not among
    /// them: no match goes over one.)
    fn samples(&self) -> Vec<u8> {
        let mut had = HashSet::new();
        let order = (b'a'..=b'z').chain(b'0'..=b'9').chain(b' '..=b'~').chain(0..=255);
        order.filter(|b| !matches!(b, b'\n' | b'\r') && had.insert(self.kind[*b as usize])).collect()
    }

    /// The most steps for one byte of a text that is made to need many; the
    /// search for one ends when there are more than `enough`.
    fn most_work(&self, enough: usize) -> usize {
        let samples = self.samples();
        let mut most = 0;
        for way in self.ways(&samples) {
            // (with a space between, too: a word that must begin and end)
            for gap in [&b""[..], b" "] {
                let once = [&way[..], gap].concat();
                let mut text = |at: usize, _: &Walk| (at < TIMES * once.len()).then(|| once[at % once.len()]);
                most = most.max(self.work_for(enough, 64 + 4 * once.len(), &mut text));
                if most > enough {
                    return most;
                }
            }
        }
        // the byte that leaves most places, each time
        let samples = &samples[..samples.len().min(24)];
        let mut trial = Walk::new(self);
        most.max(self.work_for(enough, 96, &mut |at, walk| {
            let doors = self.doors_of(0);
            let mut best = (0, samples.first().copied()?);
            for b in samples {
                trial.now.clone_from(&walk.now);
                trial.step(self, doors, *b);
                if trial.now.len() > best.0 {
                    best = (trial.now.len(), *b);
                }
            }
            (at < TEXT_LEN).then_some(best.1)
        }))
    }

    /// The most steps for one byte of the text that `byte` makes, until it
    /// is not more for `wait` bytes.
    fn work_for(&self, enough: usize, wait: usize, byte: &mut dyn FnMut(usize, &Walk) -> Option<u8>) -> usize {
        let mut walk = Walk::new(self);
        let mut text = Vec::new();
        let (mut top, mut since, mut found) = (0, 0, false);
        walk.turn();
        while text.len() - since <= wait && top <= enough {
            let at = text.len();
            if !found {
                // (what stands behind is not known yet: a letter)
                text.push(b'a');
                std::mem::swap(&mut walk.now, &mut walk.next);
                found = walk.enter(self.doors_at(&text, at), 0, 0);
                std::mem::swap(&mut walk.now, &mut walk.next);
                text.pop();
            }
            let Some(b) = byte(at, &walk) else { break };
            text.extend([b, b'a']);
            let doors = self.doors_at(&text, at + 1);
            let work = walk.work(self, doors, b);
            if work > top {
                (top, since) = (work, at);
            }
            found |= walk.step(self, doors, b).is_some();
            text.pop();
            if walk.now.is_empty() {
                // the match is as long as it gets: the next search begins
                found = false;
            }
        }
        top
    }

    /// The shortest texts that lead to the places of the pattern, the
    /// shortest first. A byte is taken that can begin a match as well, where
    /// one fits.
    fn ways(&self, samples: &[u8]) -> Vec<Vec<u8>> {
        let likes: Vec<u8> = samples.iter().filter(|b| self.begins[**b as usize]).chain(samples).copied().collect();
        // (every border holds: a way through more doors than there are)
        let doors = self.doors_of(self.open.len() - 1);
        let behind = |door: u32| {
            let (from, to, _) = doors.of[door as usize];
            doors.list[from as usize..to as usize].iter().copied()
        };
        let mut out: Vec<Vec<u8>> = Vec::new();
        let mut had: HashSet<Vec<u8>> = HashSet::new();
        let mut known = vec![false; self.waits.len()];
        let mut queue: VecDeque<(u32, Vec<u8>)> = behind(0).map(|p| (p, Vec::new())).collect();
        while let Some((place, way)) = queue.pop_front().filter(|_| out.len() < MOST_WAYS) {
            if std::mem::replace(&mut known[place as usize], true) || way.len() >= WAY_LEN {
                continue;
            }
            let mut led = Vec::new();
            for b in &likes {
                let door = self.lead(place, *b);
                if door == NO_DOOR || led.contains(&door) {
                    continue;
                }
                led.push(door);
                let mut text = way.clone();
                text.push(*b);
                if had.insert(text.clone()) {
                    out.push(text.clone());
                }
                queue.extend(behind(door).filter(|p| !known[*p as usize]).map(|p| (p, text.clone())));
            }
        }
        if out.len() <= SHORT_WAYS + SOME_WAYS + LONG_WAYS {
            return out;
        }
        let between = out.len() - SHORT_WAYS - LONG_WAYS;
        let some = (0..SOME_WAYS).map(|i| SHORT_WAYS + i * between / SOME_WAYS);
        let long = (out.len() - LONG_WAYS..out.len()).rev();
        (0..SHORT_WAYS).chain(long).chain(some).map(|i| std::mem::take(&mut out[i])).collect()
    }

    /// Are the sets of places so few that all of them can be remembered?
    fn few_sets(&self) -> bool {
        if self.nfa.look_set_any().contains_word() {
            // they are not remembered all through: a letter that is no ASCII
            // ends that
            return false;
        }
        let mut samples = self.samples();
        samples.push(b'\n');
        let stride = self.kinds.next_power_of_two();
        let mut walk = Walk::new(self);
        // a set: its places, whether it is at the start of a line, and
        // whether a match was found
        let mut known: HashSet<(Vec<u32>, bool, bool)> = HashSet::new();
        let mut queue = vec![(Vec::new(), true, false)];
        let (mut kept, mut work) = (0, 0);
        while let Some((places, fresh, found)) = queue.pop() {
            for b in &samples {
                walk.turn();
                walk.next.clear();
                walk.next.extend(places.iter().map(|p| (*p, 0)));
                for p in &places {
                    walk.seen[*p as usize] = walk.round;
                }
                // (`^` asks for the byte before, `$` for the one behind)
                let text = [if fresh { b'\n' } else { b'a' }, *b, b'\n'];
                if !found {
                    walk.enter(self.doors_at(&text, 1), 0, 0);
                }
                std::mem::swap(&mut walk.now, &mut walk.next);
                let doors = self.doors_at(&text, 2);
                work += walk.work(self, doors, *b);
                let found = walk.step(self, doors, *b).is_some() || found;
                if work > SETS_WORK {
                    return false;
                }
                if found && walk.now.is_empty() {
                    continue;
                }
                let set = (walk.now.iter().map(|p| p.0).collect::<Vec<u32>>(), *b == b'\n', found);
                if known.contains(&set) {
                    continue;
                }
                kept += 4 * stride + 5 * set.0.len() + 96;
                if kept > SETS_KEPT {
                    return false;
                }
                known.insert(set.clone());
                queue.push(set);
            }
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use super::*;
    use crate::find::scan::{Encoding, Needle, Next, Scanner};
    use crate::pattern::{build, compile, compile_as_typed, syntax_of, Care, Rules, NFA_LIMIT, PATTERN_TOO_LARGE};
    use regex_automata::nfa::thompson;

    const LINES: Rules = Rules { case: false, word: false, lines: true };

    fn crowd(pattern: &str, rules: Rules) -> Crowd {
        Crowd::new(nfa(pattern, rules)).unwrap()
    }

    fn work_and_sets(pattern: &str, rules: Rules) -> (usize, bool) {
        let c = crowd(pattern, rules);
        (c.most_work(usize::MAX), c.few_sets())
    }

    fn nfa(pattern: &str, rules: Rules) -> NFA {
        let config = thompson::Config::new().nfa_size_limit(Some(NFA_LIMIT)).which_captures(thompson::WhichCaptures::None);
        let inner = if rules.word { format!(r"\b{{start-half}}(?:{pattern})\b{{end-half}}") } else { pattern.to_string() };
        thompson::Compiler::new().syntax(syntax_of(rules)).configure(config).build(&inner).unwrap()
    }

    /// 34 letters and digits, none twice, and the same backwards.
    const LONG: &str = "kzqvhjxwpbgmfytdnclrsoeaui01234567";

    fn backwards() -> String {
        LONG.chars().rev().collect()
    }

    /// Where a count is refused, no larger count in the same place is taken:
    /// neither when the text of the trial would have to be longer, nor when
    /// what comes before is a long word, or one of several.
    #[test]
    fn a_larger_count() {
        const COUNTS: &[usize] = &[50, 200, 700, 2000, 3000, 6000, 9000, 12_000, 20_000];
        let (w, v) = (LONG, backwards());
        let shapes = [
            "x.{0,N}y".to_string(),
            "x[^y]{N}y".into(),
            "ab[a-z0-9]{0,N}!".into(),
            format!("{w}[a-z0-9]{{0,N}}!"),
            format!("{w}[a-z0-9]{{N}}!"),
            format!("({w}|{v})[a-z0-9]{{0,N}}!"),
            format!("({w}|{v}|{}|{})[a-z0-9]{{0,N}}!", &w[5..], &v[7..]),
            format!("{w}{}[a-z0-9]{{0,N}}!", &v[..20]),
        ];
        for shape in shapes {
            for case in [true, false] {
                let rules = Rules { case, ..LINES };
                let taken: Vec<bool> = COUNTS.iter().map(|n| compile_as_typed(&shape.replace('N', &n.to_string()), rules, Care::Full).is_ok()).collect();
                eprintln!("{shape} {case}: {taken:?}");
                let first = taken.iter().position(|t| !t);
                assert!(first.is_some_and(|at| at > 0 && taken[at..].iter().all(|t| !t)), "{shape} {case}: {taken:?}");
            }
        }
    }

    /// The longest way is tried, however many shorter ones there are: here
    /// the one through the last word.
    #[test]
    fn the_longest_way_is_tried() {
        let words: Vec<String> = (b'a'..=b'z').map(|b| format!("{}{}", b as char, "-0-1-2")).collect();
        let long = "_1234567890-1234567890-1234567890";
        let c = crowd(&format!("({}|{long})[a-z]{{0,9}}!", words.join("|")), LINES);
        let ways = c.ways(&c.samples());
        assert_eq!(ways.len(), SHORT_WAYS + SOME_WAYS + LONG_WAYS);
        assert!(ways.iter().any(|way| way.starts_with(long.as_bytes())), "{:?}", ways.iter().map(|w| String::from_utf8_lossy(w)).collect::<Vec<_>>());
    }

    /// Words that must begin and end are tried with a space between: here the
    /// text without one begins a single match, and the byte that leaves most
    /// places never is the space.
    #[test]
    fn a_way_is_tried_with_a_space_behind_it() {
        let rules = Rules { word: true, ..LINES };
        let c = crowd("k[a-z ]{0,9000}!", rules);
        let work = c.most_work(usize::MAX);
        assert!(work > MOST_WORK, "{work}");
        assert!(compile_as_typed("k[a-z ]{0,9000}!", rules, Care::Full).is_err());
        // the same without the space in the repeat: one match at a time
        assert!(crowd("k[a-z]{0,9000}!", rules).most_work(usize::MAX) < 100);
    }

    /// A text that has too many sets is walked for a while before the sets
    /// are tried again, and for longer each time; after an easy text it is
    /// for less.
    #[test]
    fn the_sets_are_left_alone_after_a_bad_text() {
        let Some(c) = compile("x.{0,150}y", LINES).unwrap().crowd else { panic!("no crowd") };
        let state = |c: &Crowd| c.memory.lock().unwrap().as_ref().map(|m| (m.pause, m.next_pause)).unwrap();
        let mut dice = 1u64;
        let bad: Vec<u8> = (0..PAUSE)
            .map(|_| {
                dice ^= dice << 13;
                dice ^= dice >> 7;
                dice ^= dice << 17;
                if dice % 3 == 0 { b'x' } else { b'a' }
            })
            .collect();
        assert!(c.find_in(&bad, 0, PAUSE).is_none());
        assert_eq!(state(&c), (PAUSE, 2 * PAUSE));
        // (walked: the half of it, and the rest)
        c.find_in(&bad, 0, PAUSE / 2);
        assert_eq!(state(&c), (PAUSE / 2, 2 * PAUSE));
        c.find_in(&bad, 0, PAUSE);
        assert_eq!(state(&c), (0, 2 * PAUSE));
        let mut next = 2 * PAUSE;
        for _ in 0..8 {
            c.find_in(&bad, 0, PAUSE);
            assert_eq!(state(&c), (next, MAX_PAUSE.min(2 * next)));
            next = MAX_PAUSE.min(2 * next);
            c.memory.lock().unwrap().as_mut().unwrap().pause = 0;
        }
        assert_eq!(next, MAX_PAUSE);
        // an easy text: what it had takes off
        c.find_in(&vec![b'a'; 1 << 20], 0, 1 << 20);
        assert_eq!(state(&c), (0, MAX_PAUSE - (1 << 20)));
    }

    /// Patterns people type, and what they grow to: all are taken.
    const TAKEN: &[&str] = &[
        "needle",
        r"\w+",
        r"\w+@\w+\.\w{2,}",
        r"[\w.+-]{1,20}@[\w-]{1,20}(\.[\w-]{1,20})+",
        r"\d{1,3}(\.\d{1,3}){3}",
        r"^\s*(def|class)\s+\w+",
        r"^.{80,}$",
        r"^.{200,400}$",
        r"\s+$",
        r"error.{0,200}timeout",
        r"foo.*bar.*baz",
        r"foo.{0,300}bar",
        "\"[^\"]{0,500}\"",
        "[^,]{150},",
        "[^,]{50,},",
        r"[0-9a-f]{32,128}",
        r"[A-Za-z0-9+/]{76,2000}={0,2}",
        r"\w{50}",
        r"[A-Z][a-z]{3,40}([ -][A-Z][a-z]{3,40}){1,4}",
        r"(?s)a.{0,60}b",
        r"(?-u:a.{0,100}b)",
        "-{180}",
        r"x.{0,160}y",
        r"(x{3}|yy){0,40}",
        r"x(.a){0,3000}y",
        r"<a [^>]*href=[^>]{0,1000}>",
        r"\{[^{}]{0,1000}\}",
        r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s+\d{1,2},?\s+\d{4}",
        r"TODO|FIXME|XXX|HACK",
        r"(a+)+$",
        r"(a|aa)+$",
    ];

    /// These have large sets, and few of them. (Not with whole words: the
    /// sets are not remembered over a letter that is no ASCII.)
    const FEW_SETS: &[&str] = &["[^,]{400},", "[^,]{0,400},", "-{1000}", "[0-9a-f]{1000}", "\"[^\"]{3000}\"", "^.{3000,}$"];

    /// Patterns that a text can make slow, each in its own way.
    const REFUSED: &[&str] = &[
        r"[^\x00]{3000}b",
        // (these two are not far above the bound)
        r"x.{0,200}y",
        r"x.{300}y",
        r"x.{0,3000}y",
        r"x.{3000}y",
        r"(?-u:x.{0,3000}y)",
        r"[a-c]x.{0,3000}y",
        r"abcdefgh.{0,3000}y",
        r"x[^y]{3000}y",
        r"x(..){0,1000}y",
        r"(x|y).{1000}(x|y)",
        r".*x.{1000}",
        r"\bx.{0,3000}y",
        r"(a?){1000}b(a?){1000}c",
        r"(ab|ba|aa).{0,2000}c",
    ];

    #[test]
    fn a_pattern_a_text_can_make_slow_is_refused() {
        let mut wrong = Vec::new();
        for text in TAKEN {
            for (word, case) in [(false, false), (true, true)] {
                let rules = Rules { case, word, lines: true };
                if let Err(e) = compile(text, rules) {
                    wrong.push(format!("{text} {rules:?} {:?} {:?}", work_and_sets(text, rules), e.detail));
                }
            }
        }
        for text in FEW_SETS {
            if let Err(e) = compile(text, LINES) {
                wrong.push(format!("{text} {:?} {:?}", work_and_sets(text, LINES), e.detail));
            }
        }
        for text in REFUSED {
            if compile_as_typed(text, LINES, Care::Full).map(drop).map_err(|e| e.code.as_str()) != Err(PATTERN_TOO_LARGE) {
                wrong.push(format!("{text} is taken: {:?}", work_and_sets(text, LINES)));
            }
            // (a name is short: nothing is refused for a rename)
            assert!(compile(text, Rules { lines: false, ..LINES }).is_ok(), "{text}");
        }
        assert!(wrong.is_empty(), "{wrong:#?}");
    }

    /// A text of `byte`'s bytes in which nothing matches: where a byte ends a
    /// match, another one is asked for (`byte(true)`), and after some of
    /// them the line ends.
    fn without_match(crowd: &Crowd, len: usize, byte: &mut dyn FnMut(bool) -> u8) -> Vec<u8> {
        let mut text: Vec<u8> = Vec::with_capacity(len + 1);
        let mut walk = Walk::new(crowd);
        let mut before: Vec<Place> = Vec::new();
        while text.len() < len {
            let at = text.len();
            before.clone_from(&walk.now);
            let mut good = false;
            for n in 0..16 {
                let b = byte(n > 0);
                // (what stands behind is not known yet: a letter)
                text.extend([b, b'a']);
                walk.now.clone_from(&before);
                walk.turn();
                for (place, _) in &before {
                    walk.seen[*place as usize] = walk.round;
                }
                std::mem::swap(&mut walk.now, &mut walk.next);
                walk.enter(crowd.doors_at(&text, at), 0, 0);
                std::mem::swap(&mut walk.now, &mut walk.next);
                good = walk.step(crowd, crowd.doors_at(&text, at + 1), b).is_none();
                text.pop();
                if good {
                    break;
                }
                text.pop();
            }
            if !good {
                text.push(b'\n');
                walk.now.clear();
            }
        }
        text
    }

    /// The slowest speed of `pattern` over lines that are made for it, in
    /// MiB a second, and what the line is made of.
    fn slowest(pattern: &str, rules: Rules, each: Duration, seed: &mut u64) -> (f64, String) {
        let mut next = |n: usize| {
            *seed ^= *seed << 13;
            *seed ^= *seed >> 7;
            *seed ^= *seed << 17;
            (*seed % n as u64) as usize
        };
        let crowd = crowd(pattern, rules);
        let kinds = crowd.samples();
        // the ways that need most work first
        // (letters mostly: a byte that is half a character ends most matches)
        let other = move |next: &mut dyn FnMut(usize) -> usize| if next(8) > 0 { kinds[next(kinds.len().min(4))] } else { kinds[next(kinds.len())] };
        let mut ways = crowd.ways(&crowd.samples());
        ways.sort_by_cached_key(|way| std::cmp::Reverse(crowd.work_for(usize::MAX, 500, &mut |at, _| way.get(at % way.len()).copied())));
        ways.truncate(3);
        let made = compile(pattern, rules).unwrap();
        let needle = Needle::Text(compile(pattern, rules).unwrap());
        let mut worst = (f64::MAX, String::new());
        for way in ways.iter().chain([&Vec::new()]) {
            for noise in [0, 100, 20, 5] {
                let mut plan = std::collections::VecDeque::new();
                let text = without_match(&crowd, 1 << 16, &mut |again| {
                    if !again && plan.is_empty() && !way.is_empty() && (noise == 0 || next(noise) > 0) {
                        plan.extend(way.iter().copied());
                    }
                    let own = if again { None } else { plan.pop_front() };
                    own.unwrap_or_else(|| other(&mut next))
                });
                if text.split(|b| *b == b'\n').any(|line| made.find(line).is_some()) {
                    // (the border of a word came out another way)
                    continue;
                }
                let measure = |each: Duration| {
                    let mut s = Scanner::new(&needle, Encoding::Utf8, false);
                    let (began, mut done) = (Instant::now(), 0);
                    for block in text.chunks_exact(1 << 16).cycle() {
                        if began.elapsed() > each {
                            break;
                        }
                        let found = s.feed(block, false, &mut || Ok(()), &mut |_| Ok(())).unwrap();
                        if found == Next::Enough {
                            // (two blocks make a match: this one is not counted)
                            s.restart();
                        } else {
                            done += block.len();
                        }
                    }
                    done as f64 / began.elapsed().as_secs_f64() / (1 << 20) as f64
                };
                let mut speed = measure(each);
                if speed < 3.0 {
                    // (the machine may have been at something else)
                    speed = (0..3).map(|_| measure(6 * each)).fold(speed, f64::max);
                }
                if speed < worst.0 {
                    worst = (speed, format!("{:?} noise {noise}", String::from_utf8_lossy(way)));
                }
            }
        }
        worst
    }

    /// Made-up patterns with the pieces that make many places. The bound is
    /// on the places; the speed is measured with
    /// `cargo test --release -- --ignored --nocapture the_slowest_pattern`.
    fn made(next: &mut dyn FnMut(usize) -> usize) -> String {
        const PIECES: &[&str] = &["x", "ab", ".", "[^x]", r"\w", r"\d", "[a-c]", r"\s", "(a|bc)", r"(?-u:\w)", "\u{e4}", r"\b", "foo", ".*", "(x.)"];
        let mut out = String::new();
        for _ in 0..1 + next(5) {
            let piece = PIECES[next(PIECES.len())];
            out.push_str(piece);
            if next(2) == 0 && !matches!(piece, ".*" | r"\b") {
                let n = [2, 10, 40, 100, 200, 400][next(6)];
                out.push_str(&match next(4) {
                    0 => format!("{{{n}}}"),
                    1 => format!("{{0,{n}}}"),
                    2 => format!("{{{n},}}"),
                    _ => format!("{{{},{n}}}", n / 2),
                });
            }
        }
        out
    }

    #[test]
    #[ignore = "measures the speed: run it alone, in a release build"]
    fn the_slowest_pattern_that_is_taken() {
        let mut seed = 0x1234_5678_9ABC_DEFFu64;
        let mut all: Vec<(String, Rules)> = TAKEN.iter().flat_map(|p| [false, true].map(|word| (p.to_string(), Rules { word, ..LINES }))).collect();
        // at the bound
        for n in [60, 100, 150, 165, 200, 250] {
            all.extend([format!("x.{{0,{n}}}y"), format!("x.{{{n}}}y"), format!("(?-u:x.{{0,{n}}}y)"), format!("(?-u:x.{{{n}}}y)"), format!("(x|y).{{{n}}}(x|y)")].map(|p| (p, LINES)));
        }
        let mut dice = 0xFEED_BEEFu64;
        let mut next = |n: usize| {
            dice ^= dice << 13;
            dice ^= dice >> 7;
            dice ^= dice << 17;
            (dice % n as u64) as usize
        };
        for _ in 0..150 {
            all.push((made(&mut next), LINES));
        }
        // a long word before the places, and the largest count that is taken
        let (w, v) = (LONG, backwards());
        // (the last two are longer than the ways that are tried: there the
        // size of the automaton is the bound)
        let shapes = [
            format!("{w}[a-z0-9]{{0,N}}!"),
            format!("{w}[a-z0-9]{{N}}!"),
            format!("({w}|{v})[a-z0-9]{{0,N}}!"),
            format!("{w}{}[a-z0-9]{{0,N}}!", &v[..32]),
            format!("{w}{}[a-z0-9]{{N}}!", &v[..32]),
        ];
        for shape in shapes {
            for case in [true, false] {
                let rules = Rules { case, ..LINES };
                let (mut low, mut high) = (1, 100_000);
                while high - low > 1 + low / 50 {
                    let middle = (low + high) / 2;
                    if compile(&shape.replace('N', &middle.to_string()), rules).is_ok() {
                        low = middle;
                    } else {
                        high = middle;
                    }
                }
                let pattern = shape.replace('N', &low.to_string());
                let needle = Needle::Text(compile(&pattern, rules).unwrap());
                let word = if shape.contains(&v[..32]) && !shape.contains('|') { format!("{w}{}", &v[..32]) } else { w.to_string() };
                let text: Vec<u8> = word.bytes().cycle().take(2 << 20).collect();
                let mut s = Scanner::new(&needle, Encoding::Utf8, false);
                let began = Instant::now();
                for block in text.chunks(1 << 16) {
                    s.feed(block, false, &mut || Ok(()), &mut |_| Ok(())).unwrap();
                }
                println!("long word: {:7.3} MiB/s, {:5} steps: {pattern} (case: {case})", 2.0 / began.elapsed().as_secs_f64(), crowd(&pattern, rules).most_work(usize::MAX));
            }
        }
        let (mut taken, mut rows) = (0, Vec::new());
        for (pattern, rules) in all {
            let began = Instant::now();
            let ok = compile(&pattern, rules).is_ok();
            let asked = began.elapsed();
            if asked > Duration::from_millis(300) {
                println!("compiled in {asked:?}: {pattern} {ok}");
            }
            if !ok {
                continue;
            }
            taken += 1;
            let (speed, line) = slowest(&pattern, rules, Duration::from_millis(20), &mut seed);
            let (places, few) = work_and_sets(&pattern, rules);
            if speed < 2.0 {
                println!("{speed:7.2} MiB/s, {places:5} steps: {pattern} (word: {}), line of {line}", rules.word);
            }
            rows.push((speed, places, few, pattern, rules.word, line));
        }
        rows.sort_by(|a, b| a.0.total_cmp(&b.0));
        for r in rows.iter().take(40) {
            println!("{:7.2} MiB/s, {:5} steps, few sets: {}, {} (word: {}), line of {}", r.0, r.1, r.2, r.3, r.4, r.5);
        }
        println!("{taken} patterns taken");
        // (no speed is promised: what the numbers are is in the module text)
        assert!(rows[0].0 >= 0.05, "{:?}", rows[0]);
    }

    /// A pattern that can match nothing is the library's, or refused.
    #[test]
    fn a_match_that_takes_nothing() {
        for text in [r"(.*x.{0,9}y)?", r"(?-u:(.*x.{0,9}y)?)", r"(ab|.*x.{0,9}b)?"] {
            assert!(work_and_sets(text, LINES).0 > SMALL_WORK, "{text}");
            let library = build(text, &syntax_of(LINES), Care::None).unwrap();
            let own = compile(text, LINES).unwrap();
            for line in ["", "a", "\u{e4}x12y", "xxab", "\u{e4}\u{4e2d}xxxxxxxxxxxxxxxxxxxx"] {
                for from in 0..=line.len() {
                    assert_eq!(own.find_in(line.as_bytes(), from, line.len()), library.find_in(line.as_bytes(), from, line.len()), "{text} {line} {from}");
                }
            }
        }
        // (one match at a time: few places)
        assert!(compile("(x.{0,200}y)?", LINES).is_ok());
        assert_eq!(compile("(.*x.{0,200}y)?", LINES).unwrap_err().code.as_str(), PATTERN_TOO_LARGE);
    }

    /// Both ways of `Crowd` against the library, for made-up patterns and
    /// texts: the same match, wherever the search begins and ends.
    #[test]
    fn the_same_matches_as_the_library() {
        const PIECES: &[&str] = &[
            "x", "ab", ".", "[^x]", r"\w", "[a-c]", r"\s", "(a|bc)", "(a|ab)", r"(?-u:\w)", "\u{e4}", r"\b", r"\B", "^", "$", "a*", "b+?", ".*", ".*?", "(x.)", "(a?)", r"(?-u:\xC3)",
        ];
        const REPEAT: &[&str] = &["", "", "", "{2}", "{0,5}", "{0,5}?", "{3,}", "{2,40}", "?", "+"];
        const LETTERS: &[&str] = &["x", "a", "b", "c", " ", "\n", "\u{e4}", "\u{4e2d}", "y", "ab", "xx"];
        let mut dice = 0x0BAD_CAFE_1234_5678u64;
        let mut next = |n: usize| {
            dice ^= dice << 13;
            dice ^= dice >> 7;
            dice ^= dice << 17;
            (dice % n as u64) as usize
        };
        let (mut patterns, mut matches, mut crowded) = (0, 0, 0);
        while patterns < 1500 {
            let mut text = String::new();
            for _ in 0..1 + next(5) {
                let piece = PIECES[next(PIECES.len())];
                text.push_str(piece);
                if !matches!(piece, "^" | "$" | r"\b" | r"\B" | "a*" | "b+?" | ".*" | ".*?") {
                    text.push_str(REPEAT[next(REPEAT.len())]);
                }
            }
            let rules = Rules { case: next(2) == 0, word: next(4) == 0, lines: true };
            let whole = if rules.word { format!(r"\b{{start-half}}(?:{text})\b{{end-half}}") } else { text.clone() };
            // the library alone, and what is asked for here
            let library = build(&whole, &syntax_of(rules), Care::None).unwrap();
            let own = Crowd::new(nfa(&text, rules)).unwrap();
            if own.nfa.has_empty() {
                continue;
            }
            patterns += 1;
            let taken = compile(&text, rules).ok();
            crowded += taken.as_ref().is_some_and(|p| p.crowd.is_some()) as usize;
            for _ in 0..12 {
                let mut data: Vec<u8> = Vec::new();
                for _ in 0..next(60) {
                    match next(12) {
                        0 => data.push(next(256) as u8),
                        _ => data.extend_from_slice(LETTERS[next(LETTERS.len())].as_bytes()),
                    }
                }
                let (from, to) = match next(2) {
                    0 => (0, data.len()),
                    _ => {
                        let from = next(data.len() + 1);
                        (from, from + next(data.len() - from + 1))
                    }
                };
                let want = library.find_in(&data, from, to);
                matches += want.is_some() as usize;
                assert_eq!(own.walk(&mut Walk::new(&own), &data, from, to), want, "{text} {rules:?} {:?} {from} {to}", String::from_utf8_lossy(&data));
                if let Some(p) = &taken {
                    assert_eq!(p.find_in(&data, from, to), want, "{text} {rules:?} {:?} {from} {to}", String::from_utf8_lossy(&data));
                }
            }
        }
        assert!(matches > 2000 && crowded > 50, "{matches} {crowded}");
    }

    /// When the sets are too many to remember, the walk goes on, and the
    /// matcher that remembers has another try at the next text.
    #[test]
    fn a_text_with_too_many_sets() {
        let p = compile("xx.{0,60}yy", LINES).unwrap();
        let own = p.crowd.as_ref().unwrap();
        let mut dice = 77u64;
        let mut hard = Vec::new();
        while hard.len() < 60_000 {
            dice = dice.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            hard.push(if dice >> 62 == 0 { b'a' } else { b'x' });
        }
        hard.extend_from_slice(b"xx yy");
        let end = hard.len();
        let found = p.find(&hard).unwrap();
        assert_eq!(found.end(), end);
        assert_eq!(Some(found), own.walk(&mut Walk::new(own), &hard, 0, end));
        assert_eq!(p.find(&hard[..end - 1]), None);
        assert_eq!(p.find(b"a xx y yy").map(|m| (m.start(), m.end())), Some((2, 9)));
    }
}

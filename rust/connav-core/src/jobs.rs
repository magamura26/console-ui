//! The job queue: file operations that run on engine threads.
//!
//! A job is one operation over a list of sources (`ops.rs` has the
//! operations, `trash.rs` the trash). `JobQueue::submit` gives it an id and
//! returns at once; the job runs on a thread of its own (through
//! `sys::spawn`, so it is counted) as soon as fewer than `limit` jobs are
//! running. A caller learns what happens from the event queue and reads the
//! numbers when it likes:
//!
//! ```text
//! ("job", id, "state", state)     the job is now queued, running, paused,
//!                                 waiting, done, failed or cancelled
//! ("job", id, "progress")         the counters moved: read `JobQueue::list`
//! ("job", id, "question", qid, kind, code, path, other,
//!        src_size, src_mtime_ns, dst_size, dst_mtime_ns)
//!                                 the job waits for `JobQueue::answer`
//! ```
//!
//! States. `queued`: no thread yet. `running`. `paused`: `pause` was
//! called; the job stopped before its next chunk or entry and does no I/O
//! until `resume`. `waiting`: the job posted a question and does no I/O
//! until the answer. `done`: it went through all its sources (the counters
//! `errors` and `skipped` say whether everything was done). `failed`: it
//! ended on an error, or a panic was caught (`internal`); the other jobs
//! and the queue go on. `cancelled`: `cancel` was called, or a question was
//! answered with `cancel`.
//!
//! What stays bounded. A job posts at most one `progress` event until its
//! counters are read (`list` or `get`), and not more often than every
//! `PROGRESS_EVERY`; a `state` event per change of state, which only a call
//! of the caller or an answer brings about; a question waits for its
//! answer. So a caller that does not poll finds a queue that does not grow
//! while a job works. A line of a job's log has a kind (`LogKind`: an
//! error, an entry left out, a note) and its number among all lines the
//! job wrote. Of each kind the last `LOG_KEEP` lines are kept, so lines
//! of one kind, however many, push out no line of another: a job that
//! leaves out a hundred thousand entries still has its errors. The
//! counts of the lines written and kept are in the job's summary: every
//! error the job counts is a line that was written, and every entry it
//! counts as left out is one, so a count of written lines above the count
//! of kept ones says that lines of that kind are not there to read (the
//! bound, or errors that are known by their number only: `log_counted`). Its
//! results are kept up to `RESULT_KEEP` (a search: up to its option
//! `max_results`), and `Summary::found` counts all. Ended jobs are kept, the newest `ENDED_KEEP`, until
//! `forget`: an older one goes with its log and its results, and `get`
//! then knows it no more. `forget` of a job that has not ended drops it the
//! moment it ends.
//!
//! Locks. A job's state is behind one mutex that is held for a few
//! statements at a time and never across I/O, a wait for an answer (that
//! is a condition variable, which gives the lock back) or a call into a
//! provider. The queue's own mutex guards only the list of jobs.
//!
//! `busy()` of the engine counts a job while it runs. A job that is paused
//! or waits for an answer does not count (its event was posted before it
//! went to rest), so a caller that polls "while busy" may stop; `resume`,
//! `answer` and `cancel` make it count again before they return. A job that
//! has been inside one call of the system for longer than `STUCK_AFTER` (a
//! share that went away, a drive that spins up) does not count either, as
//! long as that call lasts: it has nothing to tell, and a caller that polls
//! "while busy" would poll for nothing. The moment the call returns the job
//! counts again, and what it then tells is an event, which makes the
//! engine busy by itself. The same rule as for the look of a listing
//! (`listing.rs`, `CHECK_GRACE`).

use std::collections::VecDeque;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::allow::Allowed;
use crate::engine::{Shared, Working};
use crate::error::{Code, Error, Result};
use crate::events::{lock, Event, Value};
use crate::local::Away;
use crate::location::Location;
use crate::ops;
use crate::provider::{Control, NETWORK_LINK};
use crate::sys;
use crate::temp;
use crate::text::Text;

/// Jobs that run at the same time unless `set_limit` says otherwise. A job
/// that is paused or waits for an answer does not take a place.
pub const DEFAULT_LIMIT: usize = 4;
/// The least time between two `progress` events of one job.
pub const PROGRESS_EVERY: Duration = Duration::from_millis(50);
/// Log lines kept per job, of each kind (`LogKind`).
pub const LOG_KEEP: usize = 500;
/// Results kept per job; a job that would have more fails with `limit`.
pub const RESULT_KEEP: usize = 10_000;
/// Ended jobs kept until they are forgotten.
pub const ENDED_KEEP: usize = 64;
/// How long a job may be inside one call before it stops counting as work
/// (see the module text).
pub const STUCK_AFTER: Duration = Duration::from_secs(2);
/// The stack of a job's thread, in bytes. A job goes one call deeper for
/// every folder level, down to `ops::MAX_DEPTH`. A build without
/// optimisation used between 2 and 3 MiB for a copy, a move and a delete
/// of a tree of that depth (measured with `RUST_MIN_STACK`), which is more
/// than the 2 MiB a thread has by default; this is five times that. A
/// stack that overflows ends the process, not the job.
pub const JOB_STACK: usize = 16 << 20;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Copy,
    Move,
    Delete,
    Mkdir,
    Link,
    Attrs,
    Checksum,
    Size,
    Parts,
    Pack,
    /// `find.rs`
    Find,
    /// `ops/renaming.rs`
    Rename,
    /// `ops/verify.rs`
    Verify,
    /// `compare.rs`
    Compare,
    /// `ops/syncing.rs`
    Sync,
    /// `compare/twins.rs`
    Duplicates,
}

impl Kind {
    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Copy => "copy",
            Kind::Move => "move",
            Kind::Delete => "delete",
            Kind::Mkdir => "mkdir",
            Kind::Link => "link",
            Kind::Attrs => "attrs",
            Kind::Checksum => "checksum",
            Kind::Size => "size",
            Kind::Parts => "parts",
            Kind::Pack => "pack",
            Kind::Find => "find",
            Kind::Rename => "rename",
            Kind::Verify => "verify",
            Kind::Compare => "compare",
            Kind::Sync => "sync",
            Kind::Duplicates => "duplicates",
        }
    }

    pub fn parse(text: &str) -> Result<Kind> {
        Ok(match text {
            "copy" => Kind::Copy,
            "move" => Kind::Move,
            "delete" => Kind::Delete,
            "mkdir" => Kind::Mkdir,
            "link" => Kind::Link,
            "attrs" => Kind::Attrs,
            "checksum" => Kind::Checksum,
            "size" => Kind::Size,
            "parts" => Kind::Parts,
            "pack" => Kind::Pack,
            "find" => Kind::Find,
            "rename" => Kind::Rename,
            "verify" => Kind::Verify,
            "compare" => Kind::Compare,
            "sync" => Kind::Sync,
            "duplicates" => Kind::Duplicates,
            other => return Err(Error::new(Code::InvalidArgument).with_detail(format!("no job kind {other}"))),
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum State {
    Queued,
    Running,
    Paused,
    Waiting,
    Done,
    Failed,
    Cancelled,
}

impl State {
    pub fn as_str(self) -> &'static str {
        match self {
            State::Queued => "queued",
            State::Running => "running",
            State::Paused => "paused",
            State::Waiting => "waiting",
            State::Done => "done",
            State::Failed => "failed",
            State::Cancelled => "cancelled",
        }
    }

    pub fn ended(self) -> bool {
        matches!(self, State::Done | State::Failed | State::Cancelled)
    }
}

/// A point inside an operation where a test steps in (swap a folder for a
/// link, cancel, pause, panic). Compiled into tests only.
#[cfg(test)]
pub type Seam = Arc<dyn Fn(&Job, &str, &Text) + Send + Sync>;

/// What to do. `options` are checked by `ops::Options::parse` at `submit`.
#[derive(Clone)]
pub struct Spec {
    pub kind: Kind,
    pub sources: Vec<Location>,
    pub destination: Option<Location>,
    pub options: ops::Options,
    #[cfg(test)]
    pub seam: Option<Seam>,
    /// In the place of `archive::MAX_NODES`, see `ops`, `most_taken`.
    #[cfg(test)]
    pub most_taken: Option<u64>,
}

impl Spec {
    pub fn new(kind: Kind, sources: Vec<Location>, destination: Option<Location>, options: ops::Options) -> Spec {
        Spec {
            kind,
            sources,
            destination,
            options,
            #[cfg(test)]
            seam: None,
            #[cfg(test)]
            most_taken: None,
        }
    }
}

/// The numbers of a job. A total is None until it is known.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Counters {
    /// Entries finished: files, links, and folders that were made, removed
    /// or renamed as a whole.
    pub files_done: u64,
    pub files_total: Option<u64>,
    pub bytes_done: u64,
    pub bytes_total: Option<u64>,
    /// The entry the job works on, as a location text.
    pub current: Text,
    /// Bytes a second, smoothed.
    pub speed: f64,
    /// Entries that failed and were left out.
    pub errors: u64,
    /// Entries left out because of an answer or a rule (see the log).
    pub skipped: u64,
    /// How far the file in hand is, from its start: a copy that was resumed
    /// begins with the bytes that were there. None: no file is being copied
    /// or summed.
    pub file_done: Option<u64>,
    /// The size of that file; None too when the source does not tell it.
    pub file_total: Option<u64>,
    /// Where `current` goes, as a location text, once its name there is
    /// settled; empty before that and for a job that writes nothing.
    pub target: Text,
    /// The totals are not final: the sources are being counted, or some are
    /// counted only when the job comes to them.
    pub counting: bool,
}

impl Counters {
    /// The job comes to the entry `path`.
    pub fn come_to(&mut self, path: &Text) {
        self.current = path.clone();
        self.target = Text::new();
        self.put_down();
    }

    /// No file is in hand any more.
    pub fn put_down(&mut self) {
        self.file_done = None;
        self.file_total = None;
    }
}

/// A question a job waits on.
#[derive(Clone, Debug, PartialEq)]
pub struct Question {
    /// Counts from 1 inside the job; `answer` names it.
    pub id: u64,
    /// `exists`, `error`, `name`, `trash` or `unpack` (see `ops.rs`).
    pub kind: &'static str,
    /// Which case: an error code, or the word of the conflict.
    pub code: String,
    /// What it is about: the destination of a conflict, the entry of an error.
    pub path: Text,
    /// The source of a conflict.
    pub other: Option<Text>,
    pub src_size: Option<u64>,
    pub src_mtime_ns: Option<i128>,
    pub dst_size: Option<u64>,
    pub dst_mtime_ns: Option<i128>,
}

impl Question {
    pub fn new(kind: &'static str, code: &str, path: &Text) -> Question {
        Question {
            id: 0,
            kind,
            code: code.to_string(),
            path: path.clone(),
            other: None,
            src_size: None,
            src_mtime_ns: None,
            dst_size: None,
            dst_mtime_ns: None,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Answer {
    pub choice: String,
    /// The same answer for every later question of this kind and code.
    pub for_all: bool,
    /// The new name, for `rename`.
    pub name: Option<Text>,
}

/// The answers each kind of question takes.
pub fn choices(kind: &str) -> &'static [&'static str] {
    match kind {
        "exists" => &["overwrite", "skip", "rename", "append", "resume", "newer", "cancel"],
        "error" => &["retry", "skip", "skip-all", "cancel"],
        "name" => &["skip", "rename", "cancel"],
        "trash" => &["delete", "skip", "cancel"],
        "unpack" => &["continue", "cancel"],
        _ => &[],
    }
}

/// What a line of a job's log is about.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LogKind {
    /// Something went wrong; the entry is counted in `errors`.
    Error,
    /// An entry was left out, by an answer or by a rule; it is counted in
    /// `skipped`.
    LeftOut,
    /// Something a reader should know; no counter goes with it.
    Note,
}

impl LogKind {
    /// The kinds, in the order of the counts in `Summary`.
    pub const ALL: [LogKind; 3] = [LogKind::Error, LogKind::LeftOut, LogKind::Note];

    /// The word a caller gets for the kind.
    pub fn as_str(self) -> &'static str {
        match self {
            LogKind::Error => "error",
            LogKind::LeftOut => "left-out",
            LogKind::Note => "note",
        }
    }
}

/// One line of a job's log: what was left out or went wrong, as a code.
#[derive(Clone, Debug, PartialEq)]
pub struct LogLine {
    /// Which line it is among all lines the job wrote, from 0. A reader
    /// sees by the numbers where lines are no longer kept.
    pub number: u64,
    pub kind: LogKind,
    pub code: String,
    pub path: Text,
    pub errno: i32,
    pub detail: Option<String>,
    /// For the code `network-link`: the link that is not passed and its
    /// text, as `Error::path` and `Error::link` name them. The text is None
    /// where it cannot be read, and where no link but the place itself is on
    /// another machine.
    pub link: Option<(Text, Option<Text>)>,
    /// `Error::reason`.
    pub reason: Option<&'static str>,
}

/// A copy of what a job is like now.
#[derive(Clone, Debug)]
pub struct Summary {
    pub id: u64,
    pub kind: Kind,
    pub state: State,
    pub counters: Counters,
    pub question: Option<Question>,
    /// Why it failed.
    pub error: Option<Error>,
    /// Log lines written so far (also those no longer kept).
    pub log_lines: u64,
    /// The same for each kind, in the order of `LogKind::ALL`.
    pub log_written: [u64; 3],
    /// Log lines that are kept, for each kind.
    pub log_kept: [u64; 3],
    /// Results that are kept.
    pub results: u64,
    /// Results there were in all: more than `results` for a job that finds
    /// more than it keeps (`Job::found`).
    pub found: u64,
}

/// The log of one job: of each kind the last `LOG_KEEP` lines.
#[derive(Default)]
struct Log {
    kept: [VecDeque<LogLine>; 3],
    written: [u64; 3],
}

impl Log {
    fn lines(&self) -> u64 {
        self.written.iter().sum()
    }

    fn push(&mut self, kind: LogKind, code: &str, path: &Text, errno: i32, detail: Option<&str>, link: Option<(Text, Option<Text>)>, reason: Option<&'static str>) {
        let number = self.lines();
        let kept = &mut self.kept[kind as usize];
        if kept.len() >= LOG_KEEP {
            kept.pop_front();
        }
        kept.push_back(LogLine { number, kind, code: code.to_string(), path: path.clone(), errno, detail: detail.map(str::to_string), link, reason });
        self.written[kind as usize] += 1;
    }

    /// `lines` lines of `kind` that are counted and numbered and not kept:
    /// nothing is known of them but that they are.
    fn count(&mut self, kind: LogKind, lines: u64) {
        self.written[kind as usize] += lines;
    }

    /// Up to `max` kept lines whose number is `start` or more, in the order
    /// they were written.
    fn read(&self, start: u64, max: usize) -> Vec<LogLine> {
        let mut lines: Vec<&LogLine> = self.kept.iter().flatten().filter(|line| line.number >= start).collect();
        lines.sort_by_key(|line| line.number);
        lines.into_iter().take(max).cloned().collect()
    }

    fn kept(&self) -> [u64; 3] {
        [self.kept[0].len() as u64, self.kept[1].len() as u64, self.kept[2].len() as u64]
    }
}

struct Gate {
    state: State,
    counters: Counters,
    question: Option<Question>,
    answer: Option<Answer>,
    next_question: u64,
    error: Option<Error>,
    log: Log,
    results: Vec<Vec<Value>>,
    found: u64,
    /// A `progress` event is out and the counters were not read since.
    progress_out: bool,
    last_event: Option<Instant>,
    /// For the speed: when and at how many bytes it was last worked out.
    sample: Option<(Instant, u64)>,
    /// Held while the job counts as work (see the module text).
    working: Option<Working>,
}

pub struct Job {
    pub id: u64,
    pub spec: Spec,
    /// Cancelled by `cancel`; every provider call of the job gets it.
    pub ctl: Control,
    shared: Arc<Shared>,
    /// What came through temp panels.
    pub(crate) through: temp::Through,
    pause: AtomicBool,
    /// The job got its thread (it may have ended since).
    has_thread: AtomicBool,
    /// `forget` was called before the job ended: it goes when it ends.
    forgotten: AtomicBool,
    /// When the job was made, and the milliseconds from then to the last
    /// moment its thread was between two calls (`sign`).
    born: Instant,
    alive: AtomicU64,
    gate: Mutex<Gate>,
    wake: Condvar,
}

impl Job {
    fn gate(&self) -> MutexGuard<'_, Gate> {
        lock(&self.gate)
    }

    fn post_state(&self, state: State) {
        self.shared.events.push(Event::new("job", self.id).with("state").with(state.as_str()));
    }

    /// For an operation, between two chunks and two entries: ends with
    /// `cancelled` once the job was cancelled, and stays here while the job
    /// is paused.
    pub fn checkpoint(&self) -> Result<()> {
        self.sign();
        self.ctl.check()?;
        if !self.pause.load(Ordering::Acquire) {
            return Ok(());
        }
        let mut gate = self.gate();
        if !self.pause.load(Ordering::Acquire) {
            return Ok(());
        }
        while self.pause.load(Ordering::Acquire) && !self.ctl.is_cancelled() {
            // Also when this thread wakes and finds the job paused again: a
            // `resume` has said "running" for it, and a `pause` came before
            // it moved. Without this the job would rest and show `running`.
            if gate.state != State::Paused || gate.working.is_some() {
                if gate.state != State::Paused {
                    gate.state = State::Paused;
                    self.post_state(State::Paused);
                }
                gate.sample = None;
                gate.counters.speed = 0.0;
                let resting = gate.working.take();
                drop(gate);
                drop(resting);
                gate = self.gate();
                continue;
            }
            gate = self.wake.wait(gate).unwrap_or_else(|poisoned| poisoned.into_inner());
        }
        self.back_to_work(&mut gate);
        drop(gate);
        self.ctl.check()
    }

    /// The job goes on after a rest. `resume` and `answer` have done this
    /// already, so that the state they leave is the one a caller reads
    /// next; a cancel leaves it to the job.
    fn back_to_work(&self, gate: &mut Gate) {
        self.sign();
        if gate.working.is_none() {
            gate.working = Some(self.shared.working());
        }
        if gate.state != State::Running {
            gate.state = State::Running;
            self.post_state(State::Running);
        }
    }

    /// Posts `question` and waits for the answer. `cancelled` when the job
    /// is cancelled meanwhile or the answer is `cancel`.
    pub fn ask(&self, mut question: Question) -> Result<Answer> {
        self.ctl.check()?;
        let mut gate = self.gate();
        question.id = gate.next_question;
        gate.next_question += 1;
        let event = Event::new("job", self.id)
            .with("question")
            .with(question.id)
            .with(question.kind)
            .with(question.code.as_str())
            .with(question.path.clone())
            .with(question.other.clone())
            .with(question.src_size)
            .with(question.src_mtime_ns.map(Value::Int).unwrap_or(Value::None))
            .with(question.dst_size)
            .with(question.dst_mtime_ns.map(Value::Int).unwrap_or(Value::None));
        gate.question = Some(question);
        gate.answer = None;
        gate.state = State::Waiting;
        gate.sample = None;
        gate.counters.speed = 0.0;
        self.post_state(State::Waiting);
        self.shared.events.push(event);
        let resting = gate.working.take();
        drop(gate);
        drop(resting);
        let mut gate = self.gate();
        while gate.answer.is_none() && !self.ctl.is_cancelled() {
            gate = self.wake.wait(gate).unwrap_or_else(|poisoned| poisoned.into_inner());
        }
        gate.question = None;
        let answer = gate.answer.take();
        self.back_to_work(&mut gate);
        drop(gate);
        self.ctl.check()?;
        match answer {
            Some(a) if a.choice == "cancel" => Err(Error::cancelled()),
            Some(a) => Ok(a),
            None => Err(Error::cancelled()),
        }
    }

    /// Changes the counters, works out the speed and posts a `progress`
    /// event when one is due.
    pub fn update(&self, change: impl FnOnce(&mut Counters)) {
        let now = Instant::now();
        self.alive.store(now.duration_since(self.born).as_millis() as u64, Ordering::Relaxed);
        let mut gate = self.gate();
        change(&mut gate.counters);
        let bytes = gate.counters.bytes_done;
        match gate.sample {
            None => gate.sample = Some((now, bytes)),
            Some((when, at)) => {
                let passed = now.duration_since(when);
                if passed >= Duration::from_millis(250) {
                    let rate = bytes.saturating_sub(at) as f64 / passed.as_secs_f64();
                    let old = gate.counters.speed;
                    gate.counters.speed = if old > 0.0 { 0.5 * old + 0.5 * rate } else { rate };
                    gate.sample = Some((now, bytes));
                }
            }
        }
        let due = gate.last_event.is_none_or(|t| now.duration_since(t) >= PROGRESS_EVERY);
        if due && !gate.progress_out {
            gate.progress_out = true;
            gate.last_event = Some(now);
            self.shared.events.push(Event::new("job", self.id).with("progress"));
        }
    }

    /// The job's thread is between two calls: it is not stuck in one.
    fn sign(&self) {
        self.alive.store(self.born.elapsed().as_millis() as u64, Ordering::Relaxed);
    }

    /// Has the job's thread been inside one call for longer than
    /// `STUCK_AFTER`, while the job counts as work?
    fn stuck(&self) -> bool {
        let since = self.born.elapsed().saturating_sub(Duration::from_millis(self.alive.load(Ordering::Relaxed)));
        since > STUCK_AFTER && self.gate().working.is_some()
    }

    /// The job is over: what it worked on is not kept with it.
    fn let_go(&self) {
        if let Some(task) = &self.spec.options.task {
            task.let_go();
        }
    }

    /// What the engine shares (providers, events).
    pub fn shared(&self) -> &Arc<Shared> {
        &self.shared
    }

    /// Adds a line to the log. The caller counts: an error in `errors`,
    /// an entry left out in `skipped`.
    pub fn log(&self, kind: LogKind, code: &str, path: &Text, errno: i32, detail: Option<&str>) {
        self.gate().log.push(kind, code, path, errno, detail, None, None);
    }

    /// Adds a line about `path` that says what the error `e` says; one of
    /// the code `network-link` with the link.
    pub fn log_error(&self, kind: LogKind, e: &Error, path: &Text) {
        let link = e.path.clone().filter(|_| e.code == Code::Other(NETWORK_LINK)).map(|link| (link, e.link.clone()));
        self.gate().log.push(kind, e.code.as_str(), path, e.errno, e.detail.as_deref(), link, e.reason);
    }

    /// Counts `lines` lines of `kind` that have no text: errors (or
    /// entries left out) of which only the number is known. They are lines
    /// the log got and does not keep, so the counts of the written lines
    /// stay those of the job's counters.
    pub fn log_counted(&self, kind: LogKind, lines: u64) {
        self.gate().log.count(kind, lines);
    }

    /// Adds a result; `limit` when the job has `RESULT_KEEP` already.
    pub fn result(&self, values: Vec<Value>) -> Result<()> {
        let mut gate = self.gate();
        if gate.results.len() >= RESULT_KEEP {
            return Err(Error::new(Code::Limit).with_detail("too many results for one job"));
        }
        gate.results.push(values);
        gate.found += 1;
        Ok(())
    }

    /// Counts a result, and keeps it when fewer than `keep` are kept: for a
    /// job that goes on however much it finds.
    pub fn found(&self, values: Vec<Value>, keep: usize) {
        let mut gate = self.gate();
        gate.found += 1;
        if gate.results.len() < keep {
            gate.results.push(values);
        }
    }

    /// Pauses the job from inside, at a seam.
    #[cfg(test)]
    pub fn pause_now(&self) {
        self.pause.store(true, Ordering::Release);
    }

    /// What the job says of itself now, at a seam.
    #[cfg(test)]
    pub fn counters(&self) -> Counters {
        self.gate().counters.clone()
    }

    /// A test's hook (see `Seam`).
    #[cfg(test)]
    pub fn seam(&self, point: &str, path: &Text) {
        if let Some(seam) = self.spec.seam.as_ref() {
            seam(self, point, path);
        }
    }

    #[cfg(not(test))]
    #[inline(always)]
    pub fn seam(&self, _point: &str, _path: &Text) {}

    fn summary(&self, read: bool) -> Summary {
        let mut gate = self.gate();
        if read {
            gate.progress_out = false;
        }
        Summary {
            id: self.id,
            kind: self.spec.kind,
            state: gate.state,
            counters: gate.counters.clone(),
            question: gate.question.clone(),
            error: gate.error.clone(),
            log_lines: gate.log.lines(),
            log_written: gate.log.written,
            log_kept: gate.log.kept(),
            results: gate.results.len() as u64,
            found: gate.found,
        }
    }
}

struct Inner {
    shared: Arc<Shared>,
    queue: Mutex<Queue>,
}

struct Queue {
    /// Every job that is known, in the order of the ids.
    jobs: Vec<Arc<Job>>,
    limit: usize,
}

/// The jobs of one engine.
pub struct JobQueue {
    inner: Arc<Inner>,
}

impl JobQueue {
    pub fn new(shared: &Arc<Shared>) -> JobQueue {
        JobQueue {
            inner: Arc::new(Inner { shared: shared.clone(), queue: Mutex::new(Queue { jobs: Vec::new(), limit: DEFAULT_LIMIT }) }),
        }
    }

    /// Takes a job and returns its id at once.
    /// A source or a destination in a temp panel is the real entry
    /// (`temp::for_job`); a search goes through a panel itself.
    pub fn submit(&self, spec: Spec) -> Result<u64> {
        self.submit_sided(spec, None, None)
    }

    /// `submit` for a job with a set of links that may be passed for each
    /// source (`sided`) in the place of the option `away`, and with a number
    /// that was taken for it before.
    pub(crate) fn submit_sided(&self, mut spec: Spec, sided: Option<Vec<Allowed>>, id: Option<u64>) -> Result<u64> {
        ops::check(&spec)?;
        let shared = &self.inner.shared;
        let away = &spec.options.away;
        let sources = sided.filter(|sets| sets.len() == spec.sources.len()).unwrap_or_else(|| vec![away.clone(); spec.sources.len()]);
        let mut through = temp::Through { sources, destination: away.clone(), panels: Vec::new() };
        let mut table = Away::new();
        if spec.kind != Kind::Find {
            for (at, loc) in spec.sources.iter_mut().enumerate().filter(|(_, loc)| loc.scheme == temp::SCHEME) {
                *loc = temp::for_job(shared, loc, Some(at), &mut table, &mut through)?;
            }
            for loc in spec.destination.iter_mut().filter(|loc| loc.scheme == temp::SCHEME) {
                *loc = temp::for_job(shared, loc, None, &mut table, &mut through)?;
            }
        }
        let id = id.unwrap_or_else(|| shared.next_id());
        let job = Arc::new(Job {
            id,
            spec,
            ctl: Control::new(),
            shared: shared.clone(),
            through,
            pause: AtomicBool::new(false),
            has_thread: AtomicBool::new(false),
            forgotten: AtomicBool::new(false),
            born: Instant::now(),
            alive: AtomicU64::new(0),
            gate: Mutex::new(Gate {
                state: State::Queued,
                counters: Counters::default(),
                question: None,
                answer: None,
                next_question: 1,
                error: None,
                log: Log::default(),
                results: Vec::new(),
                found: 0,
                progress_out: false,
                last_event: None,
                sample: None,
                working: None,
            }),
            wake: Condvar::new(),
        });
        job.post_state(State::Queued);
        lock(&self.inner.queue).jobs.push(job);
        Inner::start_waiting(&self.inner);
        Ok(id)
    }

    fn find(&self, id: u64) -> Option<Arc<Job>> {
        lock(&self.inner.queue).jobs.iter().find(|j| j.id == id).cloned()
    }

    /// Every job that is known, oldest first. Reading the counters lets
    /// each job post its next `progress` event.
    pub fn list(&self) -> Vec<Summary> {
        let jobs: Vec<Arc<Job>> = lock(&self.inner.queue).jobs.clone();
        jobs.iter().map(|j| j.summary(true)).collect()
    }

    pub fn get(&self, id: u64) -> Option<Summary> {
        self.find(id).map(|j| j.summary(true))
    }

    /// Has the job ended, or is it not known (any more)?
    pub(crate) fn has_ended(&self, id: u64) -> bool {
        self.find(id).is_none_or(|j| j.gate().state.ended())
    }

    /// How often a call of job `id` rested between two tries.
    #[cfg(test)]
    pub fn rests(&self, id: u64) -> usize {
        self.find(id).map_or(0, |j| j.ctl.rests.load(Ordering::Acquire))
    }

    /// Up to `max` results of job `id` from the `start`-th on.
    pub fn results(&self, id: u64, start: usize, max: usize) -> Option<Vec<Vec<Value>>> {
        let job = self.find(id)?;
        let gate = job.gate();
        Some(gate.results.iter().skip(start).take(max).cloned().collect())
    }

    /// Up to `max` log lines of job `id` from the `start`-th line it ever
    /// wrote, in the order they were written; lines that are no longer
    /// kept are left out, and the numbers of the lines show where.
    pub fn log(&self, id: u64, start: u64, max: usize) -> Option<Vec<LogLine>> {
        let job = self.find(id)?;
        let gate = job.gate();
        Some(gate.log.read(start, max))
    }

    /// Stops the job before its next chunk or entry. False when there is
    /// no such job or it has ended.
    pub fn pause(&self, id: u64) -> bool {
        let Some(job) = self.find(id) else { return false };
        let mut gate = job.gate();
        if gate.state.ended() {
            return false;
        }
        job.pause.store(true, Ordering::Release);
        if gate.state == State::Queued {
            // it has no thread that could go to rest: it is paused as it is
            gate.state = State::Paused;
            job.post_state(State::Paused);
        }
        true
    }

    pub fn resume(&self, id: u64) -> bool {
        let Some(job) = self.find(id) else { return false };
        {
            let mut gate = job.gate();
            if gate.state.ended() || !job.pause.load(Ordering::Acquire) {
                return false;
            }
            job.pause.store(false, Ordering::Release);
            if gate.state == State::Paused && job.started() {
                job.back_to_work(&mut gate);
            } else if gate.state == State::Paused && !job.started() {
                gate.state = State::Queued;
                job.post_state(State::Queued);
            }
            job.wake.notify_all();
        }
        Inner::start_waiting(&self.inner);
        true
    }

    /// Ends the job as soon as it can stop: before its next chunk or entry.
    pub fn cancel(&self, id: u64) -> bool {
        let Some(job) = self.find(id) else { return false };
        {
            let mut gate = job.gate();
            if gate.state.ended() {
                return false;
            }
            job.ctl.cancel();
            if !job.started() {
                job.let_go();
                gate.state = State::Cancelled;
                job.post_state(State::Cancelled);
            } else {
                // a job at rest wakes to end: its question is void
                gate.question = None;
                job.back_to_work(&mut gate);
            }
            job.wake.notify_all();
        }
        Inner::start_waiting(&self.inner);
        true
    }

    /// Answers question `question` of job `id`. False when the job does not
    /// wait on that question (any more); `invalid-argument` for a choice the
    /// question does not take.
    pub fn answer(&self, id: u64, question: u64, choice: &str, for_all: bool, name: Option<Text>) -> Result<bool> {
        let Some(job) = self.find(id) else { return Ok(false) };
        let mut gate = job.gate();
        let Some(asked) = gate.question.as_ref() else { return Ok(false) };
        if asked.id != question || gate.answer.is_some() {
            return Ok(false);
        }
        if !choices(asked.kind).contains(&choice) {
            return Err(Error::new(Code::InvalidArgument).with_detail(format!("no answer {choice} to a question of kind {}", asked.kind)));
        }
        if asked.kind == "name" && choice == "rename" && name.is_none() {
            return Err(Error::new(Code::InvalidArgument).with_detail("rename needs a name"));
        }
        gate.answer = Some(Answer { choice: choice.to_string(), for_all, name });
        gate.question = None;
        job.back_to_work(&mut gate);
        job.wake.notify_all();
        Ok(true)
    }

    /// Drops an ended job from the list: true. A job that has not ended
    /// stays for now and is dropped the moment it ends (false, as for a job
    /// that is not known): a caller that gave up on a job need not come
    /// back for it.
    pub fn forget(&self, id: u64) -> bool {
        let mut queue = lock(&self.inner.queue);
        let Some(at) = queue.jobs.iter().position(|j| j.id == id) else { return false };
        if !queue.jobs[at].gate().state.ended() {
            queue.jobs[at].forgotten.store(true, Ordering::Release);
            return false;
        }
        queue.jobs.remove(at);
        true
    }

    /// How many jobs count as work and are stuck in one call (see the
    /// module text): `Engine::busy` leaves them out.
    pub fn stuck(&self) -> usize {
        let jobs: Vec<Arc<Job>> = lock(&self.inner.queue).jobs.clone();
        jobs.iter().filter(|j| j.stuck()).count()
    }

    /// The state of a job, without reading its counters.
    #[cfg(test)]
    pub fn peek_state(&self, id: u64) -> Option<State> {
        self.find(id).map(|j| j.summary(false).state)
    }

    /// How many jobs run at the same time (at least one).
    pub fn set_limit(&self, limit: usize) {
        lock(&self.inner.queue).limit = limit.max(1);
        Inner::start_waiting(&self.inner);
    }
}

impl Drop for JobQueue {
    /// The engine goes: every job is told to stop. A job thread ends at its
    /// next chunk or entry and leaves what `cancel` leaves.
    fn drop(&mut self) {
        let jobs: Vec<Arc<Job>> = lock(&self.inner.queue).jobs.clone();
        for job in jobs {
            let mut gate = job.gate();
            if !gate.state.ended() {
                job.ctl.cancel();
                if !job.started() {
                    gate.state = State::Cancelled;
                }
                job.wake.notify_all();
            }
        }
    }
}

impl Job {
    /// Did the job get its thread? One that did not is `queued`, or
    /// `paused` before it ever ran.
    fn started(&self) -> bool {
        self.has_thread.load(Ordering::Acquire)
    }
}

impl Inner {
    /// Starts queued jobs while fewer than `limit` are running.
    fn start_waiting(inner: &Arc<Inner>) {
        loop {
            let next = {
                let mut queue = lock(&inner.queue);
                // a job that was forgotten while it ran goes now that it ended
                queue.jobs.retain(|j| !(j.forgotten.load(Ordering::Acquire) && j.gate().state.ended()));
                // ended jobs beyond the number that is kept go, oldest first
                let ended = queue.jobs.iter().filter(|j| j.gate().state.ended()).count();
                if ended > ENDED_KEEP {
                    let mut over = ended - ENDED_KEEP;
                    queue.jobs.retain(|j| {
                        if over > 0 && j.gate().state.ended() {
                            over -= 1;
                            return false;
                        }
                        true
                    });
                }
                let running = queue.jobs.iter().filter(|j| j.gate().state == State::Running).count();
                if running >= queue.limit {
                    return;
                }
                let next = queue.jobs.iter().find(|j| j.gate().state == State::Queued).cloned();
                let Some(job) = next else { return };
                let mut gate = job.gate();
                gate.state = State::Running;
                job.sign();
                gate.working = Some(inner.shared.working());
                job.has_thread.store(true, Ordering::Release);
                job.post_state(State::Running);
                drop(gate);
                job
            };
            let (job, queue) = (next.clone(), inner.clone());
            let spawned = sys::spawn_in("job", Some(JOB_STACK), &inner.shared.threads, move || {
                // (results of a compare are old when a job changes files there)
                job.shared.compared.touched(&job.spec);
                let outcome = catch_unwind(AssertUnwindSafe(|| ops::run(&job)));
                job.shared.compared.touched(&job.spec);
                job.let_go();
                let (state, error) = match outcome {
                    Ok(Ok(())) => (State::Done, None),
                    Ok(Err(e)) if e.code == Code::Cancelled => (State::Cancelled, None),
                    Ok(Err(e)) => (State::Failed, Some(e)),
                    Err(_) => (State::Failed, Some(Error::new(Code::Internal).with_detail("a panic inside the job"))),
                };
                let working = {
                    let mut gate = job.gate();
                    gate.state = state;
                    gate.error = error;
                    gate.question = None;
                    gate.counters.speed = 0.0;
                    job.post_state(state);
                    gate.working.take()
                };
                // the next job counts as work before this one stops counting
                Inner::start_waiting(&queue);
                drop(working);
            });
            if let Err(e) = spawned {
                next.let_go();
                let mut gate = next.gate();
                gate.state = State::Failed;
                gate.error = Some(Error::from_io_bare(&e).with_detail("cannot start a thread"));
                next.post_state(State::Failed);
                gate.working = None;
                return;
            }
        }
    }
}

#[cfg(test)]
mod log_tests {
    use super::*;

    /// A log of any length keeps a bounded number of lines: of each kind
    /// the last `LOG_KEEP`, in memory that does not grow with the lines
    /// written.
    #[test]
    fn a_log_of_any_length_keeps_a_bounded_number_of_lines() {
        let mut log = Log::default();
        let path = Text::from("p");
        log.push(LogKind::Error, "first", &path, 0, None, None, None);
        for _ in 0..100_000 {
            log.push(LogKind::LeftOut, "skipped", &path, 0, None, None, None);
        }
        log.push(LogKind::Note, "last", &path, 0, None, None, None);
        assert_eq!((log.lines(), log.written, log.kept()), (100_002, [1, 100_000, 1], [1, LOG_KEEP as u64, 1]));
        assert!(log.kept.iter().all(|kept| kept.capacity() <= 2 * LOG_KEEP + 64), "the room of the log grew with its lines");
        let lines = log.read(0, usize::MAX);
        assert_eq!(lines.len(), LOG_KEEP + 2);
        assert_eq!((lines[0].number, lines[0].kind, lines[0].code.as_str()), (0, LogKind::Error, "first"));
        assert_eq!((lines[1].number, lines[1].kind), (100_001 - LOG_KEEP as u64, LogKind::LeftOut));
        assert_eq!((lines[LOG_KEEP + 1].number, lines[LOG_KEEP + 1].kind), (100_001, LogKind::Note));
        assert!(lines.windows(2).all(|pair| pair[0].number < pair[1].number));
        // from a line on, and no more than asked for
        assert_eq!(log.read(100_000, usize::MAX), lines[LOG_KEEP..]);
        assert_eq!(log.read(1, 3), lines[1..4]);
        assert!(log.read(100_002, usize::MAX).is_empty());
    }
}

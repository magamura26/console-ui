//! SVG pictures as pixels, for `console_ui`.
//!
//! `draw` takes the bytes of a file and gives RGBA pixels at the size that is
//! wanted, or one plain line that says why not. The drawing itself is the crate
//! `resvg`. What this one adds is that a file from anywhere can be given to it:
//!
//! - Nothing the file names is opened or looked up. The two functions `usvg`
//!   asks for a picture inside a picture both answer "none" (`closed`), no
//!   folder is set, an entity of a DTD that names a file is left out, and the
//!   fonts are those of the system (`fonts`).
//! - Every step has a bound, each a named constant: `check` looks at the file
//!   before `usvg` works on it, `cost` at the finished tree before it is drawn.
//! - The work runs on a thread with a stack of its own. A panic in there is a
//!   refusal, and so is a deadline that passes.

#![forbid(unsafe_code)]

mod check;
mod cost;
mod fonts;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Condvar, Mutex, Once, PoisonError};
use std::time::{Duration, Instant};

use resvg::tiny_skia::{Pixmap, Transform};
use resvg::usvg::{roxmltree, ImageHrefResolver, Options, Resolvers, Tree};

pub use check::{
    MAX_ATTRIBUTES, MAX_CHARS, MAX_COMPARED, MAX_DATA, MAX_DEPTH, MAX_ELEMENTS, MAX_ENTITIES, MAX_GROWN, MAX_GROWTH, MAX_JOINS, MAX_KEPT,
    MAX_LOOKS, MAX_NUMBER, MAX_OUTLINED, MAX_POINTS, MAX_STOPS, MAX_STYLE_STEPS, MAX_TEXT_STEPS, MAX_VISITS,
};
pub use cost::{MAX_LAYERS, MAX_REACH, MAX_WORK};
pub use fonts::{MAX_FALLBACKS, MAX_FONTS, MAX_FONT_BYTES, READS as FONT_READS};

/// The interface of the Python module over this crate: `SVG_ABI` in
/// `console_ui/imagefmt.py`.
pub const SVG_ABI: u32 = 1;

/// Bytes of a file.
pub const MAX_BYTES: usize = 8 << 20;
/// Nodes of the XML of a file: elements, texts and comments.
pub const MAX_NODES: u32 = 600_000;
/// Pixels of a drawn picture, as for the other formats of `imagefmt.py`.
pub const MAX_PIXELS: u64 = 16_000_000;
/// Pixels of one side: with the layers of filters around it a picture stays
/// within `MAX_REACH`.
pub const MAX_SIDE: u32 = 32_767;
/// The time one drawing has when the caller names none, and at most.
pub const MAX_TIME: Duration = Duration::from_secs(30);
const STACK: usize = 64 << 20;
const THREAD: &str = "conui-svg";
/// The answer when the crates below panic.
const PANIC: &str = "SVG cannot be drawn";

/// What to draw.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Wanted {
    /// The size the file says, made smaller where that is past `MAX_PIXELS`.
    Own,
    /// As large as goes into this many pixels, in the shape of the picture.
    Fit(u32, u32),
    /// The box x, y, width, height of the picture, in the units of its own
    /// size, on exactly this many pixels.
    Part([f64; 4], u32, u32),
}

#[derive(Clone, Debug, PartialEq)]
pub struct Drawn {
    pub width: u32,
    pub height: u32,
    /// Red, green, blue, alpha of every pixel, row by row.
    pub pixels: Vec<u8>,
    /// The size the file says.
    pub own: (f32, f32),
    /// Some text has no font here and is not drawn.
    pub without_text: bool,
    /// The file has pictures inside it, which are not drawn.
    pub without_pictures: bool,
}

/// How long the caller waits.
pub(crate) struct Clock(Option<Instant>);

impl Clock {
    pub fn over(&self) -> bool {
        self.0.is_some_and(|end| Instant::now() >= end)
    }

    pub fn check(&self) -> Result<(), String> {
        if self.over() { Err(late()) } else { Ok(()) }
    }
}

fn late() -> String {
    "SVG takes too long to draw".into()
}

/// The two ways from an SVG to another file, both closed. `ImageHrefResolver`
/// asks these for every `<image>` and `<feImage>`; its own default opens files.
/// A picture held in the file itself is left out too: there is no decoder for
/// it here, and an SVG inside an SVG would pass by the checks of this crate.
fn closed(asked: &AtomicBool) -> ImageHrefResolver<'_> {
    ImageHrefResolver {
        resolve_data: Box::new(|_, _, _, _| {
            asked.store(true, Ordering::Relaxed);
            None
        }),
        resolve_string: Box::new(|_, _, _| {
            asked.store(true, Ordering::Relaxed);
            None
        }),
    }
}

/// The size in pixels, and the transform from the units of the tree to them.
fn place(own: (f32, f32), wanted: Wanted) -> Result<(u32, u32, Transform), String> {
    let (w, h) = (own.0 as f64, own.1 as f64);
    if let Wanted::Part([x, y, pw, ph], width, height) = wanted {
        if width == 0 || height == 0 || width.max(height) > MAX_SIDE || width as u64 * height as u64 > MAX_PIXELS {
            return Err("SVG is asked for at a size past the bound".into());
        }
        if ![x, y, pw, ph].iter().all(|v| v.is_finite()) || pw <= 0.0 || ph <= 0.0 {
            return Err("SVG has no such part".into());
        }
        let (sx, sy) = (width as f64 / pw, height as f64 / ph);
        let ts = Transform::from_row(sx as f32, 0.0, 0.0, sy as f32, (-x * sx) as f32, (-y * sy) as f32);
        return if ts.is_finite() { Ok((width, height, ts)) } else { Err("SVG has no such part".into()) };
    }
    let (most_w, most_h) = match wanted {
        Wanted::Fit(bw, bh) => (bw.max(1) as f64, bh.max(1) as f64),
        _ => (w.ceil().max(1.0), h.ceil().max(1.0)),
    };
    let (most_w, most_h) = (most_w.min(MAX_SIDE as f64), most_h.min(MAX_SIDE as f64));
    let mut scale = (most_w / w).min(most_h / h);
    let past = (w * scale).max(1.0) * (h * scale).max(1.0) / MAX_PIXELS as f64;
    if past > 1.0 {
        // a side of one pixel does not get any smaller
        scale *= if (w * scale).min(h * scale) > 1.0 { past.sqrt() } else { past }.recip();
    }
    let most = MAX_PIXELS as f64;
    let mut width = (w * scale).round().clamp(1.0, most_w);
    let mut height = (h * scale).round().clamp(1.0, most_h);
    if width * height > most {
        // rounded up past it
        if width > height { width = (most / height).floor() } else { height = (most / width).floor() }
    }
    let ts = Transform::from_scale((width / w) as f32, (height / h) as f32);
    if ts.is_finite() { Ok((width as u32, height as u32, ts)) } else { Err("SVG has no size".into()) }
}

/// Everything but the thread.
fn work(data: &[u8], wanted: Wanted, clock: &Clock) -> Result<Drawn, String> {
    let fonts = fonts::Fonts::new(clock);
    work_with(data, wanted, clock, &fonts)
}

fn work_with(data: &[u8], wanted: Wanted, clock: &Clock, fonts: &fonts::Fonts) -> Result<Drawn, String> {
    if data.len() > MAX_BYTES {
        return Err(format!("SVG is past a bound: more than {} MiB", MAX_BYTES >> 20));
    }
    let text = std::str::from_utf8(data).map_err(|_| "SVG is not UTF-8 text")?;
    clock.check()?;
    check::text(text, clock)?;
    clock.check()?;
    let options = roxmltree::ParsingOptions { allow_dtd: true, nodes_limit: MAX_NODES, entity_resolver: None };
    let xml = roxmltree::Document::parse_with_options(text, options).map_err(|e| match e {
        roxmltree::Error::NodesLimitReached => format!("SVG is past a bound: more than {MAX_NODES} nodes"),
        e => format!("SVG is damaged: {e}"),
    })?;
    clock.check()?;
    check::document(&xml, clock)?;

    let asked = AtomicBool::new(false);
    let options = Options { resources_dir: None, max_depth: 4 * MAX_DEPTH as u32, ..Options::default() };
    let resolvers = Resolvers { image_href: closed(&asked), font: fonts };
    let tree = Tree::from_xmltree(&xml, &options, &resolvers).map_err(|e| match e {
        resvg::usvg::Error::InvalidSize => "SVG has no size".to_string(),
        resvg::usvg::Error::ElementsLimitReached => "SVG is past a bound: its references grow to too many elements".into(),
        e => format!("SVG is damaged: {e}"),
    })?;
    drop(resolvers);
    drop(xml);
    clock.check()?;

    let own = (tree.size().width(), tree.size().height());
    let (width, height, ts) = place(own, wanted)?;
    cost::check(tree.root(), ts, width, height, clock)?;
    let mut pixmap = Pixmap::new(width, height).ok_or("SVG has no size")?;
    clock.check()?;
    resvg::render(&tree, ts, &mut pixmap.as_mut());
    Ok(Drawn {
        width,
        height,
        pixels: pixmap.take_demultiplied(),
        own,
        without_text: fonts.missing.load(Ordering::Relaxed),
        without_pictures: asked.load(Ordering::Relaxed),
    })
}

/// One drawing at a time: one that nobody waits for any more goes on until its
/// next look at the clock, and a second one beside it would double the memory.
static TURN: (Mutex<bool>, Condvar) = (Mutex::new(false), Condvar::new());

struct Turn;

impl Turn {
    fn take(end: Instant) -> Option<Turn> {
        let mut taken = TURN.0.lock().unwrap_or_else(PoisonError::into_inner);
        while *taken {
            let left = end.checked_duration_since(Instant::now())?;
            taken = TURN.1.wait_timeout(taken, left).unwrap_or_else(PoisonError::into_inner).0;
        }
        *taken = true;
        Some(Turn)
    }
}

impl Drop for Turn {
    fn drop(&mut self) {
        *TURN.0.lock().unwrap_or_else(PoisonError::into_inner) = false;
        TURN.1.notify_one();
    }
}

/// A panic writes a line to the terminal, which an app draws on. The one of a
/// drawing is caught and becomes its answer, so that line is left out.
fn quiet() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let before = std::panic::take_hook();
        std::panic::set_hook(Box::new(move |info| {
            if std::thread::current().name() != Some(THREAD) {
                before(info);
            }
        }));
    });
}

fn apart<T: Send + 'static>(time: Duration, job: impl FnOnce(&Clock) -> Result<T, String> + Send + 'static) -> Result<T, String> {
    quiet();
    let end = Instant::now() + time.min(MAX_TIME);
    let turn = Turn::take(end).ok_or_else(late)?;
    let (answer, answered) = mpsc::channel();
    let thread = std::thread::Builder::new().name(THREAD.into()).stack_size(STACK).spawn(move || {
        let clock = Clock(Some(end));
        let done = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| job(&clock)));
        drop(turn);
        let _ = answer.send(done.unwrap_or_else(|_| Err(PANIC.into())));
    });
    thread.map_err(|_| "SVG cannot be drawn: no thread for it")?;
    let left = end.saturating_duration_since(Instant::now());
    answered.recv_timeout(left).unwrap_or_else(|_| Err(late()))
}

/// Draw the SVG file `data` holds within `time` (None: `MAX_TIME`).
pub fn draw(data: &[u8], wanted: Wanted, time: Option<Duration>) -> Result<Drawn, String> {
    if data.len() > MAX_BYTES {
        return Err(format!("SVG is past a bound: more than {} MiB", MAX_BYTES >> 20));
    }
    let data = data.to_vec();
    apart(time.unwrap_or(MAX_TIME), move |clock| work(&data, wanted, clock))
}

#[cfg(test)]
mod tests;

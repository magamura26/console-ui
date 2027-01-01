//! What a file would cost, found out before `usvg` works on it.
//!
//! `usvg` replaces every reference inside a file by what it refers to: a `use`
//! by a copy of its target, a marker once for each point of a path, a clip
//! path, a mask or a pattern once for each element that has it. A small file can
//! ask for any amount of memory that way, and the crate has no bound of its own
//! for most of them. `text` looks at the bytes before they are parsed,
//! `document` adds up what would come out and refuses what is past a bound.
//! Where the exact number would need the work itself, the number here is the
//! larger one.
//!
//! The XML parser, `usvg` and the parser of style sheets cannot be stopped once
//! they run. What ends them is that everything in them that takes more than one
//! look at each byte is counted here first, each kind with a bound of its own.
//! The counting itself goes through the file a fixed number of times, and looks
//! at the clock while it does.

use std::cell::Cell;
use std::collections::{HashMap, HashSet};

use resvg::usvg::roxmltree::{Document, Node};
use simplecss::{AttributeOperator, DeclarationTokenizer, Element, PseudoClass, StyleSheet};
use svgtypes::{PathParser, PathSegment};

use crate::Clock;

/// Elements a file may hold.
pub const MAX_ELEMENTS: usize = 250_000;
/// Elements inside one another, a reference counting as one more step in.
/// Everything in `usvg` and in the renderer that calls itself goes along these
/// steps, and so does giving the tree back: this is the bound of the stack.
pub const MAX_DEPTH: usize = 200;
/// Bytes the entities of a file may grow to.
pub const MAX_ENTITIES: u64 = 8 << 20;
/// Elements, attributes, characters of text and bytes of attribute values once
/// every reference is replaced by what it refers to.
pub const MAX_GROWN: u64 = 1_000_000;
pub const MAX_ATTRIBUTES: u64 = 6_000_000;
pub const MAX_CHARS: u64 = 100_000;
pub const MAX_DATA: u64 = 48 << 20;
/// Points of outlines, once arcs are curves and every reference is followed.
pub const MAX_POINTS: u64 = 12_000_000;
/// Steps of setting text: every span of a text goes through all of that text,
/// and a long text takes more for each letter than a short one.
pub const MAX_TEXT_STEPS: u64 = 10_000_000;
/// Bytes of one text that has a stroke. `usvg` makes the outline of it while it
/// reads the file, before anything else can be counted, and the letters of a text
/// are one path. This many took 870 MiB at most where it was tried, with the
/// letters that have the most lines, and 210 MiB with latin ones.
pub const MAX_OUTLINED: u64 = 5000;
/// Steps over nodes that are made once and walked over many times: comments and
/// foreign elements inside what a `use` copies, a clip path that many share.
pub const MAX_VISITS: u64 = 20_000_000;
/// Looks for a value in the elements around one, a step for each element and
/// each of its attributes, and bytes of inherited values read again.
pub const MAX_LOOKS: u64 = 4_000_000_000;
/// Bytes of the lists that every shape or every letter gets a copy of when it
/// inherits them: dashes, names of fonts, settings of fonts.
pub const MAX_KEPT: u64 = 128 << 20;
/// Pairs of a reference and a paint, clip path, mask or filter made for one
/// element: `usvg` looks through all of the second for each of the first.
pub const MAX_COMPARED: u64 = 4_000_000_000;
/// Pairs of an input and a step of one filter, of all filters together.
pub const MAX_JOINS: u64 = 500_000_000;
/// The largest number for a place, a length or a factor. An arc is made of
/// more curves the larger its radius is, up to a count without an end.
pub const MAX_NUMBER: f64 = 1e9;
/// How far relative sizes (`2em` in `2em`, `200%` in `200%`) may grow.
pub const MAX_GROWTH: f64 = 1e6;
/// Colours of one gradient.
pub const MAX_STOPS: usize = 4096;
/// References in one value, and bytes of the name in one.
const MAX_NAMES: usize = 1000;
const MAX_NAME: usize = 1024;
/// References a file names, and bytes looked through for the names in them.
const MAX_NAMED: usize = 4_000_000;
const MAX_NAME_STEPS: usize = 500_000_000;
/// Places where a pattern or a `use` stands in itself, which `usvg` cuts out
/// one after the other with a look at the whole file each time.
const MAX_CUTS: usize = 64;
/// Steps of finding which rule of a style sheet meets which element.
pub const MAX_STYLE_STEPS: u64 = 60_000_000;
/// Steps from one element to the one before it or around it that one selector
/// may take. The search for a match calls itself for each.
const MAX_CHAIN: u32 = 2000;
/// What is in the style sheets of a file: comments (the parser calls itself for
/// one after the other), parts of selectors, copies of declarations (one for
/// each selector of a rule), and bytes read to say where a value ended.
const MAX_COMMENTS: u64 = 10_000;
const MAX_SELECTORS: u64 = 500_000;
const MAX_DECLARATIONS: u64 = 1_000_000;
const MAX_SHEET_WORK: u64 = 8_000_000_000;
/// Copies of name space declarations, looks for the prefix of a name among
/// them, and pairs of attributes compared, that the XML parser makes.
const MAX_NAMESPACE_COPIES: u64 = 40_000_000;
const MAX_PREFIX_LOOKS: u64 = 1_000_000_000;
const MAX_ATTRIBUTE_PAIRS: u64 = 2_000_000_000;

const XLINK: &str = "http://www.w3.org/1999/xlink";
const SVG: &str = "http://www.w3.org/2000/svg";
const XML: &str = "http://www.w3.org/XML/1998/namespace";

type Outcome<T> = Result<T, String>;

fn past(what: &str) -> String {
    format!("SVG is past a bound: {what}")
}

const SHEET: &str = "its style sheet takes too long";
const GROWN: &str = "its references grow to too many elements";
const LARGE: &str = "its references grow too large";
const MUCH: &str = "too much text";
const DEEP: &str = "elements too deep inside one another";

/// Bounds that have to hold before the XML parser runs. It replaces entities
/// itself, any number of them, so what they can grow to is counted here.
pub fn text(text: &str, clock: &Clock) -> Outcome<()> {
    let bytes = text.as_bytes();
    let (mut longest, mut nested, mut names) = (0u64, false, 0u64);
    let mut declares = false;
    for (at, _) in text.match_indices("<!ENTITY") {
        names += 1;
        if names % 4096 == 0 {
            clock.check()?;
        }
        // the name of an entity, `SYSTEM` and the like are before the quote
        let near = &bytes[at..bytes.len().min(at + MAX_NAME)];
        let Some(open) = near.iter().position(|b| matches!(b, b'"' | b'\'' | b'>')) else {
            return Err(past("the name of an entity is too long"));
        };
        if near[open] == b'>' {
            continue;
        }
        let value = &text[at + open + 1..];
        let value = &value[..value.find(near[open] as char).unwrap_or(value.len())];
        longest = longest.max(value.len() as u64);
        nested |= value.contains('&');
        declares |= value.contains("xmlns");
    }
    let (mut refs, mut grown) = (0u64, 0u64);
    if names > 0 {
        refs = text
            .match_indices('&')
            .filter(|(at, _)| {
                let rest = &text[at + 1..];
                !["#", "amp;", "lt;", "gt;", "quot;", "apos;"].iter().any(|p| rest.starts_with(p))
            })
            .count() as u64;
        // the parser follows at most 255 references inside one
        grown = refs.saturating_mul(longest).saturating_mul(if nested { 256 } else { 1 });
        if grown > MAX_ENTITIES || refs.saturating_mul(names) > 100_000_000 {
            return Err(past("its entities grow too large"));
        }
    }
    clock.check()?;

    // An element with a name space of its own gets a copy of all it inherits.
    let mut prefixes = HashSet::new();
    let (mut declared, mut distinct) = (if declares { grown / 8 } else { 0 }, 0u64);
    for (at, _) in text.match_indices("xmlns") {
        declared += 1;
        let near = &bytes[at + 5..bytes.len().min(at + 5 + 256)];
        // one whose name does not end soon is one more, whatever its name
        distinct += match near.iter().position(|b| *b == b'=') {
            Some(end) => u64::from(prefixes.insert(near[..end].trim_ascii_end())),
            None => 1,
        };
        if declared.saturating_mul(distinct) > MAX_NAMESPACE_COPIES {
            return Err(past("too many name spaces"));
        }
    }
    let looked = bytes.iter().filter(|b| matches!(b, b':' | b'<')).count() as u64 + grown;
    if looked.saturating_mul(distinct) > MAX_PREFIX_LOOKS {
        return Err(past("too many name spaces"));
    }
    clock.check()?;

    // Every attribute of an element is compared with every other one.
    let mut pairs = refs.saturating_mul(if nested { 256 } else { 1 }).saturating_mul((longest / 4).pow(2));
    let mut count = 0u64;
    for b in bytes {
        match b {
            b'=' => count += 1,
            b'<' => {
                pairs = pairs.saturating_add(count * count);
                count = 0;
            }
            _ => {}
        }
    }
    if pairs.saturating_add(count * count) > MAX_ATTRIBUTE_PAIRS {
        return Err(past("too many attributes in one element"));
    }
    Ok(())
}

/// What the parser of style sheets makes of a text.
#[derive(Default)]
struct Css {
    /// Bytes it reads again to work out the line and the column of a place. It
    /// does that at the end of every value, and for everything it does not know.
    work: u64,
    comments: u64,
    /// Parts of selectors, and declarations times the selectors before them.
    selectors: u64,
    declarations: u64,
}

/// Whether the parser of style sheets may stop at this byte.
fn ends_word(bytes: &[u8], at: usize) -> bool {
    let word = |b: u8| b.is_ascii_alphanumeric() || b == b'_';
    let b = bytes[at];
    if b.is_ascii_whitespace() { at > 0 && word(bytes[at - 1]) } else { !word(b) }
}

/// The end of a `data:` address that starts at this parenthesis: nothing in it
/// means anything to a style sheet, whichever way it is read.
fn past_data(bytes: &[u8], open: usize) -> Option<usize> {
    if !bytes[..open].ends_with(b"url") {
        return None;
    }
    let mut at = open + 1;
    if matches!(bytes.get(at), Some(b'"' | b'\'')) {
        at += 1;
    }
    if !bytes[at..].starts_with(b"data:") {
        return None;
    }
    let plain = |b: &u8| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/' | b'=' | b',' | b';' | b':' | b'.' | b'%' | b'-' | b'_');
    Some(at + bytes[at..].iter().position(|b| !plain(b)).unwrap_or(bytes.len() - at))
}

impl Css {
    /// A list of declarations, as a `style` has it.
    fn list(text: &str) -> Css {
        let bytes = text.as_bytes();
        let mut css = Css::default();
        let (mut at, mut line) = (0, 0);
        while at < bytes.len() {
            if bytes[at] == b'\n' {
                line = at;
            }
            if ends_word(bytes, at) {
                css.work += 1 + at as u64 / 8 + (at - line) as u64;
            }
            css.comments += u64::from(bytes[at..].starts_with(b"/*"));
            at = if bytes[at] == b'(' { past_data(bytes, at).unwrap_or(at + 1) } else { at + 1 };
        }
        css
    }

    /// A whole style sheet. The parts that may hide a brace are found in the
    /// way the parser finds them. Where one does hide a brace, two ways to read
    /// the rest are possible, and all of the sheet counts as one rule.
    fn sheet(text: &str) -> Css {
        let bytes = text.as_bytes();
        let mut css = Css::list(text);
        let (mut commas, mut colons, mut inside, mut hides) = (1u64, 1u64, 0u32, false);
        let mut at = 0;
        while at < bytes.len() {
            let rest = &bytes[at..];
            let hidden = match rest[0] {
                b'/' if rest.starts_with(b"/*") => rest.windows(2).skip(2).position(|w| w == b"*/").map(|n| n + 4),
                q @ (b'"' | b'\'') => (1..rest.len()).find(|n| rest[*n] == q && (*n == 1 || rest[n - 1] != b'\\')).map(|n| n + 1),
                b'(' => rest.iter().position(|b| *b == b')').map(|n| n + 1),
                _ => Some(0),
            };
            let hidden = hidden.unwrap_or(rest.len());
            if hidden > 0 {
                hides |= rest[..hidden].iter().any(|b| matches!(b, b'{' | b'}'));
                if inside == 0 {
                    css.selectors += (at..at + hidden).filter(|n| ends_word(bytes, *n)).count() as u64;
                }
                at += hidden;
                continue;
            }
            if inside == 0 && ends_word(bytes, at) {
                css.selectors += 1;
            }
            match rest[0] {
                b',' if inside == 0 => commas += 1,
                b':' if inside > 0 => colons += 1,
                b'{' => inside += 1,
                b'}' if inside > 0 => {
                    inside -= 1;
                    if inside == 0 {
                        css.declarations = css.declarations.saturating_add(commas.saturating_mul(colons));
                        (commas, colons) = (1, 1);
                    }
                }
                _ => {}
            }
            at += 1;
        }
        css.declarations = css.declarations.saturating_add(commas.saturating_mul(colons));
        if hides {
            let count = |what: u8| 1 + bytes.iter().filter(|b| **b == what).count() as u64;
            css.declarations = count(b',').saturating_mul(count(b':'));
            css.selectors = (0..bytes.len()).filter(|n| ends_word(bytes, *n)).count() as u64;
        }
        css
    }
}

/// Refuse style sheets their parser would take too long or too much memory for.
fn sheets(sheets: &[String], clock: &Clock) -> Outcome<()> {
    let mut all = Css::default();
    for text in sheets {
        clock.check()?;
        let css = Css::sheet(text);
        all.selectors += css.selectors;
        all.comments += css.comments;
        all.declarations = all.declarations.saturating_add(css.declarations);
        // it puts all rules in order again after each sheet
        all.work = all.work.saturating_add(css.work).saturating_add(8 * all.selectors);
        if all.work > MAX_SHEET_WORK
            || all.comments > MAX_COMMENTS
            || all.selectors > MAX_SELECTORS
            || all.declarations > MAX_DECLARATIONS
        {
            return Err(past(SHEET));
        }
    }
    Ok(())
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct Load {
    nodes: u64,
    attributes: u64,
    chars: u64,
    data: u64,
    /// Points of paths, each a place for a marker.
    points: u64,
    /// Steps through the style sheet, and of setting text.
    steps: u64,
    text: u64,
    /// Nodes of any kind that are walked over, also in what is made only once.
    visits: u64,
    looks: u64,
    kept: u64,
    /// References, also in what is made only once, and the things made for one.
    named: u64,
    made: u64,
    joins: u64,
    /// Values that are taken from the element around.
    inherits: u64,
    /// The largest of its kind inside: bytes of inherited lists of a text.
    lists: u64,
    /// Bytes of a text that has a stroke where it is copied to a place with one.
    unsaid: u64,
    /// Whether an element inside has a stroke of its own.
    stroked: bool,
    /// Levels below this one, each reference one more.
    height: u64,
    /// The product of the relative sizes inside one another, at most.
    growth: f64,
}

impl Default for Load {
    fn default() -> Self {
        Load {
            nodes: 0,
            attributes: 0,
            chars: 0,
            data: 0,
            points: 0,
            steps: 0,
            text: 0,
            visits: 0,
            looks: 0,
            kept: 0,
            named: 0,
            made: 0,
            joins: 0,
            inherits: 0,
            lists: 0,
            unsaid: 0,
            stroked: false,
            height: 0,
            growth: 1.0,
        }
    }
}

impl Load {
    /// What is added up, in the order of `sums`.
    fn sums(&mut self) -> [&mut u64; 14] {
        [
            &mut self.nodes,
            &mut self.attributes,
            &mut self.chars,
            &mut self.data,
            &mut self.points,
            &mut self.steps,
            &mut self.text,
            &mut self.visits,
            &mut self.looks,
            &mut self.kept,
            &mut self.named,
            &mut self.made,
            &mut self.joins,
            &mut self.inherits,
        ]
    }

    fn add(&mut self, o: Load) {
        self.times(o, 1);
    }

    /// `o` stands inside this, `n` times.
    fn times(&mut self, mut o: Load, n: u64) {
        for (sum, more) in self.sums().into_iter().zip(o.sums()) {
            *sum = sum.saturating_add(more.saturating_mul(n));
        }
        self.inside(o);
    }

    /// `o` is met on a way down from this, whether it counts here or not.
    fn inside(&mut self, o: Load) {
        self.lists = self.lists.max(o.lists);
        self.unsaid = self.unsaid.max(o.unsaid);
        self.stroked |= o.stroked;
        self.height = self.height.max(o.height + 1);
        self.growth = self.growth.max(o.growth);
    }

    /// The larger of each.
    fn widen(&mut self, mut o: Load) {
        for (most, more) in self.sums().into_iter().zip(o.sums()) {
            *most = (*most).max(*more);
        }
        self.lists = self.lists.max(o.lists);
        self.unsaid = self.unsaid.max(o.unsaid);
        self.stroked |= o.stroked;
        self.height = self.height.max(o.height);
        self.growth = self.growth.max(o.growth);
    }

    fn check(&self) -> Outcome<()> {
        for (n, most, what) in [
            (self.nodes, MAX_GROWN, GROWN),
            (self.visits, MAX_VISITS, GROWN),
            (self.attributes, MAX_ATTRIBUTES, "its references grow to too many attributes"),
            (self.chars, MAX_CHARS, MUCH),
            (self.data, MAX_DATA, LARGE),
            (self.points, MAX_POINTS, "its outlines have too many points"),
            (self.steps, MAX_STYLE_STEPS, SHEET),
            (self.text, MAX_TEXT_STEPS, MUCH),
            (self.looks, MAX_LOOKS, "its elements inherit too much"),
            (self.kept, MAX_KEPT, "its elements inherit too much"),
            (self.named.saturating_mul(self.made), MAX_COMPARED, "its references grow to too many copies"),
            (self.joins, MAX_JOINS, "a filter in it has too many steps"),
        ] {
            if n > most {
                return Err(past(what));
            }
        }
        if self.growth > MAX_GROWTH { Err(past("its sizes grow too large")) } else { Ok(()) }
    }
}

/// The properties that name something and are inherited.
const INHERITED: [&str; 5] = ["fill", "stroke", "marker-start", "marker-mid", "marker-end"];
const PAINTS: std::ops::Range<usize> = 0..2;
const MID: usize = 3;

/// What an element has of its own.
#[derive(Default)]
struct Own {
    load: Load,
    /// Groups of targets of what counts for this element alone: clip path,
    /// mask, filter.
    refs: Vec<u32>,
    /// By `INHERITED`: None where neither the element nor its style says it.
    paints: [Option<Vec<u32>>; 5],
    /// The largest radius of a shape.
    radius: f64,
    /// What `Around` gets from this element.
    said: Around,
    /// One of the values said for its stroke is that of the element around.
    inherits_stroke: bool,
}

impl Own {
    fn growth(&mut self, times: f64) {
        self.load.growth = self.load.growth.max(times);
    }
}

/// What the elements around one have, itself with them.
#[derive(Clone, Copy, Default)]
struct Around {
    /// Elements and their attributes: a value nobody says is looked for in all.
    looks: u64,
    /// Bytes of values, all of them and the longest.
    data: u64,
    longest: u64,
    /// The largest bytes of a list of dashes, of names of fonts and of their
    /// settings, in the form a shape or a letter gets a copy of.
    dashes: u64,
    families: u64,
    settings: u64,
    /// Whether there is a stroke. None where nobody says it.
    stroke: Option<bool>,
}

impl Around {
    fn with(self, own: Around) -> Around {
        Around {
            looks: self.looks + own.looks,
            data: self.data + own.data,
            longest: self.longest.max(own.longest),
            dashes: self.dashes.max(own.dashes),
            families: self.families.max(own.families),
            settings: self.settings.max(own.settings),
            stroke: own.stroke.or(self.stroke),
        }
    }
}

struct Steps<'s>(&'s Cell<u64>);

/// An element as `usvg` shows it to the style sheet, with every look counted.
/// Past the bound it has no parent any more, so that the search ends.
struct Styled<'a, 'i, 's>(Node<'a, 'i>, &'s Steps<'s>, u32);

impl Styled<'_, '_, '_> {
    fn step(&self, n: usize) -> bool {
        let steps = self.1 .0;
        steps.set(steps.get() + 1 + n as u64 / 16);
        steps.get() <= MAX_STYLE_STEPS
    }

    /// One more element away from where the search began.
    fn further(&self) -> bool {
        if self.2 >= MAX_CHAIN {
            self.1 .0.set(MAX_STYLE_STEPS + 1);
        }
        self.step(0)
    }
}

impl Element for Styled<'_, '_, '_> {
    fn parent_element(&self) -> Option<Self> {
        if !self.further() {
            return None;
        }
        self.0.parent_element().map(|n| Styled(n, self.1, self.2 + 1))
    }

    fn prev_sibling_element(&self) -> Option<Self> {
        let mut before = self.0.prev_sibling();
        while self.further() {
            let node = before?;
            if node.is_element() {
                return Some(Styled(node, self.1, self.2 + 1));
            }
            before = node.prev_sibling();
        }
        None
    }

    fn has_local_name(&self, name: &str) -> bool {
        self.step(name.len()) && self.0.tag_name().name() == name
    }

    fn attribute_matches(&self, name: &str, operator: AttributeOperator) -> bool {
        self.step(name.len() + 4 * self.0.attributes().len())
            && self.0.attribute(name).is_some_and(|v| self.step(v.len()) && operator.matches(v))
    }

    fn pseudo_class_matches(&self, class: PseudoClass) -> bool {
        matches!(class, PseudoClass::FirstChild) && self.prev_sibling_element().is_none()
    }
}

/// The numbers of an attribute value, each with the letters or `%` after it.
fn numbers(value: &str) -> Vec<(f64, &str)> {
    let bytes = value.as_bytes();
    let mut found = Vec::new();
    let mut at = 0;
    while at < bytes.len() {
        let start = at;
        if matches!(bytes[at], b'+' | b'-') {
            at += 1;
        }
        let digits = at;
        while at < bytes.len() && bytes[at].is_ascii_digit() {
            at += 1;
        }
        if at < bytes.len() && bytes[at] == b'.' {
            at += 1;
            while at < bytes.len() && bytes[at].is_ascii_digit() {
                at += 1;
            }
        }
        if at == digits || &bytes[digits..at] == b"." {
            // no number: on to the next byte, or past a whole word
            at = start + 1;
            if bytes[start].is_ascii_alphabetic() || matches!(bytes[start], b'#' | b'_') {
                while at < bytes.len() && (bytes[at].is_ascii_alphanumeric() || matches!(bytes[at], b'_' | b'-')) {
                    at += 1;
                }
            }
            continue;
        }
        if at < bytes.len() && matches!(bytes[at], b'e' | b'E') {
            let sign = usize::from(bytes.get(at + 1).is_some_and(|b| matches!(b, b'+' | b'-')));
            if bytes.get(at + 1 + sign).is_some_and(u8::is_ascii_digit) {
                at += 1 + sign;
                while at < bytes.len() && bytes[at].is_ascii_digit() {
                    at += 1;
                }
            }
        }
        let number = value[start..at].parse().unwrap_or(f64::INFINITY);
        let unit = at;
        while at < bytes.len() && (bytes[at].is_ascii_alphabetic() || bytes[at] == b'%') {
            at += 1;
        }
        found.push((number, &value[unit..at]));
    }
    found
}

/// Pixels of an absolute unit.
fn pixels(unit: &str) -> f64 {
    match unit {
        "in" => 96.0,
        "cm" => 96.0 / 2.54,
        "mm" => 96.0 / 25.4,
        "pc" => 16.0,
        "pt" => 96.0 / 72.0,
        _ => 1.0,
    }
}

/// The curves `usvg` makes of a quarter or more of an ellipse, at most: their
/// number grows with the sixth root of the radius.
fn curves(radius: f64) -> u64 {
    // a number that is far past every bound, and still one to reckon with
    (12.0 * radius.max(0.0)).powf(1.0 / 6.0).clamp(4.0, 1e12).ceil() as u64 + 1
}

/// The points of the outline in a `d`, arcs as the curves they become.
fn outline(value: &str) -> Outcome<u64> {
    let (mut n, mut reach) = (0u64, 0f64);
    for segment in PathParser::from(value) {
        // damaged: `usvg` draws what is before that
        let Ok(segment) = segment else { break };
        let (points, x, y) = match segment {
            PathSegment::MoveTo { x, y, .. } | PathSegment::LineTo { x, y, .. } => (1, x, y),
            PathSegment::HorizontalLineTo { x, .. } => (1, x, 0.0),
            PathSegment::VerticalLineTo { y, .. } => (1, 0.0, y),
            PathSegment::CurveTo { x1, y1, x2, y2, x, y, .. } => (3, x.abs().max(x1.abs()).max(x2.abs()), y.abs().max(y1.abs()).max(y2.abs())),
            PathSegment::SmoothCurveTo { x2, y2, x, y, .. } => (3, x.abs().max(x2.abs()), y.abs().max(y2.abs())),
            PathSegment::Quadratic { x1, y1, x, y, .. } => (2, x.abs().max(x1.abs()), y.abs().max(y1.abs())),
            PathSegment::SmoothQuadratic { x, y, .. } => (2, x, y),
            PathSegment::EllipticalArc { rx, ry, x, y, .. } => {
                let (rx, ry) = (rx.abs(), ry.abs());
                if rx.max(ry) > MAX_NUMBER {
                    return Err(past("a number in it is too large"));
                }
                // Radii too small to reach the end are made larger, both by the
                // same factor: with one of them near zero the other gets huge.
                let far = reach + x.abs() + y.abs();
                let small = rx.min(ry);
                let radius = if small > 0.0 { rx.max(ry) * (2.0 * far / small).max(1.0) } else { 0.0 };
                (3 * curves(radius), x, y)
            }
            PathSegment::ClosePath { .. } => (1, 0.0, 0.0),
        };
        if x.abs().max(y.abs()) > MAX_NUMBER {
            return Err(past("a number in it is too large"));
        }
        reach += x.abs() + y.abs();
        n = n.saturating_add(points);
    }
    Ok(n)
}

/// Attributes and properties whose numbers are places, lengths or factors.
fn is_measure(name: &str) -> bool {
    matches!(
        name,
        "points" | "x" | "y" | "z" | "x1" | "y1" | "x2" | "y2" | "cx" | "cy" | "r" | "rx" | "ry" | "fx" | "fy" | "fr" | "width"
            | "height" | "dx" | "dy" | "rotate" | "transform" | "gradientTransform" | "patternTransform" | "viewBox" | "refX"
            | "refY" | "markerWidth" | "markerHeight" | "font-size" | "letter-spacing" | "word-spacing" | "stroke-width"
            | "stroke-dasharray" | "stroke-dashoffset" | "stroke-miterlimit" | "startOffset" | "textLength" | "baseline-shift"
            | "stdDeviation" | "radius" | "baseFrequency" | "numOctaves" | "order" | "kernelMatrix" | "divisor" | "bias"
            | "targetX" | "targetY" | "surfaceScale" | "diffuseConstant" | "specularConstant" | "specularExponent"
            | "limitingConeAngle" | "azimuth" | "elevation" | "pointsAtX" | "pointsAtY" | "pointsAtZ" | "k1" | "k2" | "k3"
            | "k4" | "scale" | "seed" | "values" | "tableValues" | "slope" | "intercept" | "amplitude" | "exponent" | "offset"
            | "filter" | "transform-origin"
    )
}

/// The href of an element as `usvg` takes it: the plain one before xlink's.
fn href<'a>(node: Node<'a, '_>) -> Option<&'a str> {
    let named = |space: Option<&str>| {
        node.attributes().find(|a| a.name() == "href" && a.namespace() == space).map(|a| a.value())
    };
    named(None).or_else(|| named(Some(XLINK)))
}

fn is_resource(node: &Node) -> bool {
    matches!(node.tag_name().name(), "clipPath" | "mask" | "pattern" | "filter" | "marker" | "linearGradient" | "radialGradient")
}

fn is_shape(name: &str) -> bool {
    matches!(name, "path" | "rect" | "circle" | "ellipse" | "line" | "polyline" | "polygon") || is_text(name)
}

fn is_text(name: &str) -> bool {
    matches!(name, "text" | "tspan" | "textPath" | "tref" | "a")
}

#[derive(Clone, Copy)]
enum State {
    New,
    Open,
    Done(Load),
}

/// Every element with one id. The parts of `usvg` do not agree on which one a
/// reference means, so each reference counts as the largest of them.
struct Group {
    members: Vec<u32>,
    load: Option<Load>,
    /// Clip paths in the units of the picture: made once, used by many.
    shared: bool,
    /// `usvg` makes another one for each element that refers to it.
    fresh: bool,
}

/// Looks for a value one element takes: any, one that is drawn, and one that
/// is part of a text.
const LOOKS: [u64; 3] = [10, 40, 80];

struct Weigher<'a, 'i, 'c> {
    doc: &'a Document<'i>,
    clock: &'c Clock,
    ids: HashMap<&'a str, u32>,
    groups: Vec<Group>,
    own: Vec<Own>,
    /// By node: its place in `own` and `state`, elements only.
    slot: Vec<u32>,
    state: Vec<State>,
    /// By node and property, the node whose value counts for it.
    from: Vec<[Option<u32>; 5]>,
    around: Vec<Around>,
    /// By node: bytes of text and elements below it.
    letters: Vec<u32>,
    below: Vec<u32>,
    /// Groups of clip paths that are used, each once.
    shared: Vec<u32>,
    cuts: usize,
    /// References taken from the file, bytes looked at for them, and calls of
    /// `load`: each has a bound for the whole file.
    named: Cell<usize>,
    scanned: Cell<usize>,
    calls: usize,
}

impl<'a, 'i> Weigher<'a, 'i, '_> {
    fn node(&self, id: usize) -> Node<'a, 'i> {
        self.doc.get_node((id as u32).into()).expect("a node of this document")
    }

    fn own(&self, id: usize) -> &Own {
        &self.own[self.slot[id] as usize]
    }

    /// What every `url(#id)` in `value` means.
    fn targets(&self, value: &str) -> Outcome<Vec<u32>> {
        let mut found = Vec::new();
        for (n, (at, _)) in value.match_indices("url(").enumerate() {
            if n >= MAX_NAMES {
                return Err(past("too many references in one value"));
            }
            let rest = value[at + 4..].trim_start().trim_start_matches(['"', '\'']).trim_start();
            let Some(rest) = rest.strip_prefix('#') else { continue };
            let near = &rest.as_bytes()[..rest.len().min(MAX_NAME)];
            let end = near.iter().position(|b| *b == b')');
            if end.is_none() && rest.len() > MAX_NAME {
                return Err(past("a name in it is too long"));
            }
            let end = end.unwrap_or(near.len());
            self.scanned.set(self.scanned.get() + end + 16);
            if self.scanned.get() > MAX_NAME_STEPS {
                return Err(past("too many references"));
            }
            let name = &rest[..end];
            // with quotes the name ends at the quote, without at a space or `)`
            let ends = [name.split(' ').next(), name.split('"').next(), name.split('\'').next(), Some(name)];
            let first = found.len();
            for name in ends.into_iter().flatten() {
                if let Some(group) = self.ids.get(name.trim_end()) {
                    if !found[first..].contains(group) {
                        found.push(*group);
                    }
                }
            }
        }
        self.count(found.len())?;
        Ok(found)
    }

    fn count(&self, more: usize) -> Outcome<()> {
        self.named.set(self.named.get() + more);
        if self.named.get() > MAX_NAMED { Err(past("too many references")) } else { Ok(()) }
    }

    fn linked(&self, node: Node<'a, 'i>) -> Option<u32> {
        let id = href(node)?.trim().strip_prefix('#')?;
        self.ids.get(id).copied()
    }

    /// One attribute or declaration.
    fn say(&self, own: &mut Own, node: &Node, name: &str, value: &str, parent: Option<usize>) -> Outcome<()> {
        let size = value.len() as u64;
        own.load.attributes += 1;
        own.said.looks += 1;
        match name {
            "d" => own.load.points = own.load.points.max(outline(value)?),
            "font" => {
                // a dozen others, with parts of this one
                own.load.attributes += 20;
                own.load.data += size;
                self.measure(own, node.tag_name().name(), name, value)?;
            }
            "marker" => own.load.data += 2 * size,
            _ if is_measure(name) => self.measure(own, node.tag_name().name(), name, value)?,
            _ => {}
        }
        if !matches!(name, "d" | "points") {
            own.said.data += size;
            own.said.longest = own.said.longest.max(size);
        }
        // a number takes four bytes, a name or a setting some dozens
        let parts = || value.bytes().filter(|b| *b == b',').count() as u64 + 1;
        match name {
            "stroke-dasharray" => own.said.dashes = own.said.dashes.max(4 * size),
            "font-family" | "font" => own.said.families = own.said.families.max(size + 40 * parts()),
            "font-variation-settings" => own.said.settings = own.said.settings.max(size + 40 * parts()),
            _ => {}
        }
        let places: &[usize] = match name {
            "fill" => &[0],
            "stroke" => &[1],
            "marker-start" => &[2],
            "marker-mid" => &[3],
            "marker-end" => &[4],
            "marker" => &[2, 3, 4],
            _ => &[],
        };
        let inherits = value.trim() == "inherit";
        if name == "stroke" && inherits {
            own.inherits_stroke = true;
        } else if name == "stroke" {
            // of a few values nobody knows here which one counts
            own.said.stroke = Some(own.said.stroke == Some(true) || value.trim() != "none");
        }
        if inherits {
            own.load.inherits += 1;
            own.load.data += parent.map_or(0, |p| self.around[p].longest);
        }
        let mut targets = if value.contains("url(") { self.targets(value)? } else { Vec::new() };
        if places.is_empty() {
            own.refs.append(&mut targets);
        }
        for &place in places {
            let said = own.paints[place].get_or_insert_with(Vec::new);
            said.extend(&targets);
            if inherits {
                if let Some(at) = parent.and_then(|p| self.from[p][place]) {
                    let more = self.own(at as usize).paints[place].as_deref().unwrap_or_default();
                    self.count(more.len())?;
                    own.paints[place].get_or_insert_with(Vec::new).extend(more);
                }
            }
        }
        if name == "filter" {
            // functions like `blur(1)`, each a filter of its own
            let functions = value.bytes().filter(|b| *b == b'(').count() as u64;
            own.load.nodes += functions;
            own.load.made += functions;
        }
        Ok(())
    }

    fn measure(&self, own: &mut Own, element: &str, name: &str, value: &str) -> Outcome<()> {
        let numbers = numbers(value);
        if name == "points" {
            own.load.points = own.load.points.max(numbers.len() as u64);
        }
        if name == "font-size" && matches!(value.trim(), "large" | "x-large" | "xx-large" | "larger") {
            own.growth(1.2f64.powi(3));
        }
        for (number, unit) in numbers {
            let size = number.abs();
            if size > MAX_NUMBER {
                return Err(past("a number in it is too large"));
            }
            let relative = match unit {
                "em" | "ex" => Some(size),
                "%" => Some(size / 100.0),
                _ => None,
            };
            match (name, relative) {
                ("font-size" | "font", Some(times)) => own.growth(times),
                ("width" | "height", Some(times)) if matches!(element, "svg" | "symbol" | "use") => own.growth(times),
                // of a font or a view of any size there can be
                ("r" | "rx" | "ry", Some(times)) => own.radius = own.radius.max(times * MAX_NUMBER * MAX_GROWTH),
                ("r" | "rx" | "ry", None) => own.radius = own.radius.max(size * pixels(unit)),
                _ => {}
            }
        }
        Ok(())
    }

    /// Everything an element says itself.
    fn read(&self, node: Node<'a, 'i>, sheet: &StyleSheet, taken: &Cell<u64>, context: &mut bool) -> Outcome<Own> {
        let mut own = Own::default();
        let parent = node.parent().map(|p| p.id().get_usize());
        let name = node.tag_name().name();
        own.load.nodes = 1;
        own.said.looks = 1;
        for a in node.attributes() {
            let value = a.value();
            own.load.data += value.len() as u64;
            // `usvg` passes over an attribute of any other name space, which so
            // does not hide what is inherited
            if !matches!(a.namespace(), None | Some(SVG | XLINK | XML)) {
                own.load.attributes += 1;
                continue;
            }
            if a.name() == "style" {
                let css = Css::list(value);
                own.load.looks += css.work / 4;
                if css.work > MAX_SHEET_WORK || css.comments > MAX_COMMENTS {
                    return Err(past("a style in it takes too long"));
                }
                for d in DeclarationTokenizer::from(value) {
                    *context |= d.value.contains("context-");
                    self.say(&mut own, &node, d.name, d.value, parent)?;
                }
                continue;
            }
            *context |= value.contains("context-");
            self.say(&mut own, &node, a.name(), value, parent)?;
        }
        let before = taken.get();
        // a look at the rule itself, whatever it asks for
        taken.set(before + sheet.rules.len() as u64);
        let steps = Steps(taken);
        for rule in &sheet.rules {
            if rule.selector.matches(&Styled(node, &steps, 0)) {
                taken.set(taken.get() + rule.declarations.len() as u64);
                for d in &rule.declarations {
                    // each element gets a copy of the value
                    own.load.data += d.value.len() as u64;
                    if own.load.data > MAX_DATA {
                        return Err(past(LARGE));
                    }
                    *context |= d.value.contains("context-");
                    self.say(&mut own, &node, d.name, d.value, parent)?;
                }
            }
            if taken.get() > MAX_STYLE_STEPS {
                return Err(past(SHEET));
            }
        }
        if own.inherits_stroke && own.said.stroke == Some(false) {
            // the one from around may count, wherever `none` is said besides
            own.said.stroke = None;
        }
        own.load.steps = taken.get() - before;
        if own.radius > 0.0 && matches!(name, "circle" | "ellipse" | "rect") {
            // four arcs of three points a curve; rounding may double a radius
            own.load.points = own.load.points.max(12 * curves(4.0 * own.radius));
        }
        own.load.points = own.load.points.max(2);
        Ok(own)
    }

    /// Leave out one more place that `usvg` cuts out.
    fn cut(&mut self) -> Outcome<()> {
        self.cuts += 1;
        if self.cuts > MAX_CUTS { Err("SVG refers to itself".into()) } else { Ok(()) }
    }

    /// The largest of a group, `without` some of its members.
    fn group(&mut self, group: u32, depth: usize, without: &[usize]) -> Outcome<Load> {
        let at = group as usize;
        if let Some(load) = self.groups[at].load.filter(|_| without.is_empty()) {
            return if depth as u64 + load.height > MAX_DEPTH as u64 { Err(past(DEEP)) } else { Ok(load) };
        }
        let mut most = Load::default();
        for n in 0..self.groups[at].members.len() {
            let member = self.groups[at].members[n] as usize;
            if !without.contains(&member) {
                most.widen(self.load(member, depth)?);
            }
        }
        if without.is_empty() {
            self.groups[at].load = Some(most);
        }
        Ok(most)
    }

    /// Everything reachable from this element, once for each way to it.
    ///
    /// `depth` is how far in this way to it is. One that is done already is as
    /// deep as this way and all that is inside it, whichever was met first.
    fn load(&mut self, id: usize, depth: usize) -> Outcome<Load> {
        self.calls += 1;
        if self.calls.is_multiple_of(4096) {
            self.clock.check()?;
        }
        let slot = self.slot[id] as usize;
        match self.state[slot] {
            State::Done(load) if depth as u64 + load.height > MAX_DEPTH as u64 => return Err(past(DEEP)),
            State::Done(load) => return Ok(load),
            State::Open => return Err("SVG refers to itself".into()),
            State::New => {}
        }
        if depth > MAX_DEPTH {
            return Err(past(DEEP));
        }
        self.state[slot] = State::Open;
        let node = self.node(id);
        let name = node.tag_name().name();
        let own = self.own[slot].load;
        let around = self.around[id];
        let mut sum = Load { growth: 1.0, ..own };
        for child in node.children() {
            if child.is_element() {
                let load = self.load(child.id().get_usize(), depth + 1)?;
                sum.add(load);
            } else {
                sum.visits += 1;
            }
        }
        // a stroke comes from what is around, not from what is referred to
        let stroke = self.own[slot].said.stroke;
        let (mut unsaid, stroked) = (sum.unsaid, sum.stroked || stroke == Some(true));
        // what it refers to by name
        if let Some(target) = self.linked(node).filter(|_| name != "a") {
            // `usvg` leaves out a `use` of what it stands in
            let mut inside = Vec::new();
            if name == "use" {
                let members = &self.groups[target as usize].members;
                inside.extend(node.ancestors().map(|n| n.id().get_usize()).filter(|n| members.binary_search(&(*n as u32)).is_ok()));
                for _ in &inside {
                    self.cut()?;
                }
            }
            let load = self.group(target, depth + 1, &inside)?;
            sum.add(load);
            sum.named += 1;
            if name == "textPath" {
                // every letter is looked for on every piece of the line
                let chars = self.letters[id] as u64;
                sum.text = sum.text.saturating_add(chars.saturating_mul(load.points) / 64);
            }
            if name == "tref" {
                let members = &self.groups[target as usize].members;
                sum.chars += members.iter().map(|n| self.letters[*n as usize] as u64).max().unwrap_or(0);
                sum.steps += self.slot.len() as u64 / 16;
            }
            if name == "use" {
                unsaid = unsaid.max(load.unsaid);
                if around.stroke == Some(true) && unsaid > MAX_OUTLINED {
                    return Err(past(MUCH));
                }
                // the copy looks for its values in and around the `use` too
                let looks = LOOKS[1] * around.looks + 4 * around.data;
                sum.looks = sum.looks.saturating_add(load.nodes.saturating_mul(looks));
                sum.data = sum.data.saturating_add(load.inherits.saturating_mul(around.longest));
                sum.kept = sum.kept.saturating_add(load.nodes.saturating_mul(around.dashes));
                if load.chars > 0 {
                    let fonts = around.dashes + around.families + around.settings;
                    sum.kept = sum.kept.saturating_add((load.nodes + load.chars).saturating_mul(fonts));
                }
            }
        }
        for n in 0..self.own[slot].refs.len() {
            let target = self.own[slot].refs[n];
            let load = self.group(target, depth + 1, &[])?;
            sum.named += 1;
            let group = &self.groups[target as usize];
            if group.shared {
                self.shared.push(target);
                sum.nodes += 1;
                sum.visits = sum.visits.saturating_add(load.visits);
                sum.named = sum.named.saturating_add(load.named);
                sum.inside(load);
            } else {
                sum.made += u64::from(group.fresh);
                sum.add(load);
            }
        }
        // What is inherited counts for a shape once, and for a `use` once for
        // each element of its copy, which inherits from the `use`.
        if is_shape(name) || name == "use" {
            let (nodes, places) = if name == "use" { (sum.nodes, sum.points) } else { (1, own.points) };
            for place in 0..INHERITED.len() {
                let Some(at) = self.from[id][place] else { continue };
                let at = self.slot[at as usize] as usize;
                for n in 0..self.own[at].paints[place].as_ref().map_or(0, Vec::len) {
                    let target = self.own[at].paints[place].as_ref().expect("counted")[n];
                    // a pattern whose own content inherits it: left out by `usvg`
                    let resource = node.ancestors().find(is_resource).map(|n| n.id().get_usize());
                    let inside = resource.filter(|r| self.groups[target as usize].members.binary_search(&(*r as u32)).is_ok());
                    if inside.is_some() {
                        self.cut()?;
                    }
                    let load = self.group(target, depth + 1, inside.as_slice())?;
                    let times = if PAINTS.contains(&place) || place != MID { nodes } else { places };
                    sum.times(load, times);
                    sum.named = sum.named.saturating_add(times);
                    if self.groups[target as usize].fresh {
                        sum.made = sum.made.saturating_add(times);
                    }
                    if !PAINTS.contains(&place) {
                        // each part of a marker knows the line it stands on
                        sum.kept = sum.kept.saturating_add(load.nodes.saturating_mul(times).saturating_mul(around.dashes));
                    }
                }
            }
        }
        let looks = LOOKS[usize::from(is_shape(name)) + usize::from(is_text(name))];
        sum.looks = sum.looks.saturating_add(looks * around.looks);
        if is_shape(name) {
            sum.looks = sum.looks.saturating_add(4 * around.data);
            sum.kept = sum.kept.saturating_add(around.dashes);
        }
        if is_text(name) {
            sum.lists = sum.lists.max(around.dashes + around.families + around.settings);
        }
        if name == "text" {
            // `sum` has the letters that a `tref` brings
            sum.chars += self.letters[id] as u64;
            let spans = self.below[id] as u64 + 1;
            sum.text = sum.text.saturating_add(sum.chars.saturating_mul(spans + sum.chars / 500));
            // a letter with a place of its own is a piece of text of its own
            sum.kept = sum.kept.saturating_add((spans + sum.chars).saturating_mul(sum.lists));
            if (stroked || around.stroke == Some(true)) && sum.chars > MAX_OUTLINED {
                return Err(past(MUCH));
            }
            unsaid = sum.chars;
        }
        sum.unsaid = if stroke == Some(false) { 0 } else { unsaid };
        sum.stroked = stroked;
        if name == "filter" {
            let steps = self.below[id] as u64;
            sum.joins = sum.joins.saturating_add(steps * steps).saturating_add(steps * (sum.data / 32));
        }
        sum.growth *= own.growth.max(1.0);
        sum.check()?;
        self.state[slot] = State::Done(sum);
        Ok(sum)
    }
}

/// Refuse a document that is past a bound, or would be once its references are
/// followed.
pub fn document(doc: &Document, clock: &Clock) -> Outcome<()> {
    let count = doc.descendants().count();
    let mut depth = vec![0u16; count];
    let mut ids: HashMap<&str, u32> = HashMap::new();
    let mut groups: Vec<Group> = Vec::new();
    let mut elements = 0;
    for node in doc.descendants() {
        let at = node.id().get_usize();
        if let Some(parent) = node.parent() {
            depth[at] = depth[parent.id().get_usize()] + 1;
        }
        if depth[at] as usize > MAX_DEPTH {
            return Err(past(DEEP));
        }
        if node.is_element() {
            elements += 1;
            if matches!(node.tag_name().name(), "linearGradient" | "radialGradient") && node.children().count() > 2 * MAX_STOPS {
                return Err(past("too many colours in one gradient"));
            }
            if let Some(id) = node.attribute("id") {
                let group = *ids.entry(id).or_insert_with(|| {
                    groups.push(Group { members: Vec::new(), load: None, shared: true, fresh: false });
                    groups.len() as u32 - 1
                });
                let group = &mut groups[group as usize];
                group.members.push(at as u32);
                let (shared, fresh) = kind(node);
                group.shared &= shared;
                group.fresh |= fresh;
            }
        }
    }
    drop(depth);
    if elements > MAX_ELEMENTS {
        return Err(past(&format!("more than {MAX_ELEMENTS} elements")));
    }
    clock.check()?;

    // the same text, in the same order, as `usvg` gives the parser
    let texts: Vec<String> = doc
        .descendants()
        .filter(|n| n.has_tag_name("style"))
        .filter(|n| n.attribute("type").is_none_or(|t| t.is_empty() || t.eq_ignore_ascii_case("text/css")))
        .map(|n| n.children().filter(|c| c.is_text()).filter_map(|c| c.text()).collect())
        .collect();
    sheets(&texts, clock)?;
    let mut sheet = StyleSheet::new();
    for text in &texts {
        clock.check()?;
        sheet.parse_more(text);
    }

    let mut weigher = Weigher {
        doc,
        clock,
        ids,
        groups,
        own: Vec::with_capacity(elements),
        slot: vec![0; count],
        state: vec![State::New; elements],
        from: vec![[None; 5]; count],
        around: vec![Around::default(); count],
        letters: vec![0; count],
        below: vec![0; count],
        shared: Vec::new(),
        cuts: 0,
        named: Cell::new(0),
        scanned: Cell::new(0),
        calls: 0,
    };
    let taken = Cell::new(0);
    let mut in_context = false;
    // of the file as it is, so that nothing is read on when that is past a bound
    let mut plain = Load::default();
    for (n, node) in doc.descendants().enumerate() {
        debug_assert_eq!(n, node.id().get_usize());
        if n % 1024 == 0 {
            clock.check()?;
        }
        if let Some(parent) = node.parent() {
            let parent = parent.id().get_usize();
            weigher.from[n] = weigher.from[parent];
            weigher.around[n] = weigher.around[parent];
        }
        if !node.is_element() {
            continue;
        }
        let own = if matches!(node.tag_name().namespace(), None | Some(SVG)) {
            weigher.read(node, &sheet, &taken, &mut in_context)?
        } else {
            Own::default()
        };
        for (place, said) in own.paints.iter().enumerate() {
            if said.is_some() {
                weigher.from[n][place] = Some(n as u32);
            }
        }
        weigher.around[n] = weigher.around[n].with(own.said);
        plain.add(Load { points: 0, visits: 1, ..own.load });
        plain.check()?;
        weigher.slot[n] = weigher.own.len() as u32;
        weigher.own.push(Own { load: Load { visits: 1, ..own.load }, ..own });
    }
    // from the last to the first: what is inside comes before what is around
    for n in (1..count).rev() {
        let node = weigher.node(n);
        if node.is_text() {
            weigher.letters[n] = node.text().map_or(0, str::len) as u32;
        }
        let parent = node.parent().map_or(0, |p| p.id().get_usize());
        weigher.letters[parent] += weigher.letters[n];
        weigher.below[parent] += weigher.below[n] + u32::from(node.is_element());
    }

    let mut sum = weigher.load(doc.root_element().id().get_usize(), 0)?;
    let mut shared = std::mem::take(&mut weigher.shared);
    shared.sort_unstable();
    shared.dedup();
    for group in shared {
        let load = weigher.group(group, 0, &[])?;
        sum.add(load);
    }
    if in_context {
        // `context-fill` in a marker: a copy of the paint for each marker
        let mut most = 1;
        for pattern in doc.descendants().filter(|n| n.has_tag_name("pattern")) {
            most = most.max(weigher.load(pattern.id().get_usize(), 0)?.nodes);
        }
        for n in [&mut sum.nodes, &mut sum.visits, &mut sum.looks, &mut sum.named] {
            *n = n.saturating_mul(most);
        }
        sum.made = sum.nodes;
    }
    sum.check()
}

/// Whether this is made once for all that refer to it as a clip path is, and
/// whether each reference to it makes another one.
fn kind(node: Node) -> (bool, bool) {
    let user = |name: &str, default: bool| node.attribute(name).map_or(default, |u| u == "userSpaceOnUse");
    match node.tag_name().name() {
        "clipPath" => {
            let own = !user("clipPathUnits", true);
            (!own, own)
        }
        "mask" => (false, !user("maskUnits", false) || !user("maskContentUnits", true)),
        "filter" => (false, !user("filterUnits", false) || !user("primitiveUnits", true)),
        "pattern" => (false, !user("patternUnits", false) || !user("patternContentUnits", true)),
        "linearGradient" | "radialGradient" => (false, !user("gradientUnits", false)),
        _ => (false, false),
    }
}

#[cfg(test)]
mod tests {
    use super::{text as check_text, *};

    fn text(text: &str) -> Outcome<()> {
        check_text(text, &Clock(None))
    }

    #[test]
    fn numbers_are_found_as_they_are_written() {
        let of = |v| numbers(v).into_iter().map(|(n, _)| n).collect::<Vec<_>>();
        assert_eq!(of("1,-2 3-4.5.5e1"), [1.0, -2.0, 3.0, -4.5, 5.0]);
        assert_eq!(of("translate(1e3 -.5)rotate(4)"), [1000.0, -0.5, 4.0]);
        assert_eq!(of("url(#a12) b7 . - + e5"), []);
        assert_eq!(numbers("2em 50% 3"), [(2.0, "em"), (50.0, "%"), (3.0, "")]);
        assert_eq!(of("1e999"), [f64::INFINITY]);
    }

    #[test]
    fn an_arc_counts_as_the_curves_it_becomes() {
        assert_eq!(outline("M0 0 1 1 1 1").unwrap(), 3);
        assert!(outline("M0 0A5 5 0 0 0 9 9").unwrap() < 40);
        assert!(outline("M0 0A1e-30 1e9 0 0 0 9 9").unwrap() > MAX_POINTS);
        assert!(outline("M0 0A1e39 5 0 0 0 9 9").is_err());
        assert!(outline("M0 0L1e10 0").is_err());
    }

    #[test]
    fn entities_of_drawing_programs_pass_and_a_bomb_does_not() {
        let names: String = (0..20).map(|n| format!("<!ENTITY ns{n} \"http://example/ns/{n}/of/a/usual/length\">")).collect();
        let uses: String = (0..20).map(|n| format!(" xmlns:n{n}=\"&ns{n};\"")).collect();
        assert!(text(&format!("<!DOCTYPE svg [{names}]><svg{uses}>&amp;&amp;</svg>")).is_ok());
        let many = "&a;".repeat(10_000);
        let long = "x".repeat(10_000);
        assert!(text(&format!("<!DOCTYPE svg [<!ENTITY a '{long}'>]><svg>{many}</svg>")).is_err());
        assert!(text("<!DOCTYPE svg [<!ENTITY a '0123456789'><!ENTITY b '&a;&a;'>]><svg>&b;</svg>").is_ok());
    }

    #[test]
    fn name_spaces_and_attributes_are_counted() {
        let spaces: String = (0..9000).map(|n| format!(" xmlns:a{n}='b'")).collect();
        assert!(text(&format!("<svg{spaces}>{}</svg>", "<g xmlns:c='d'/>".repeat(9000))).is_err());
        assert!(text(&format!("<svg xmlns='a'>{}</svg>", "<g xmlns='a' xmlns:c='d'/>".repeat(100_000))).is_ok());
        let attributes: String = (0..60_000).map(|n| format!(" a{n}=''")).collect();
        assert!(text(&format!("<svg{attributes}/>")).is_err());
    }
}

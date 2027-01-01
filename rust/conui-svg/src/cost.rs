//! What it takes to draw a tree at a size, found out before it is drawn.
//!
//! The renderer cannot be stopped and allocates a picture of its own for every
//! group with an opacity, a clip path, a mask or a filter and for every tile of
//! a pattern. This walk goes the way the renderer goes and adds up pixels in the
//! place of drawing them. It leaves something out only where the renderer leaves
//! the same out, so the boxes and transforms here are worked out with the very
//! operations of the renderer (`render.rs` of `resvg`), rounding and all.
//!
//! What the filler gets, and where it is held to `MAX_REACH`: outlines and what
//! a stroke makes of them (`path`, which clip paths, the boxes of views, markers
//! and symbols, the background, letters and the lines under them all are), the
//! box of a layer (`group`) and the box of a mask (`mask`). A clip path, a tile
//! of a pattern and a filter have no box of their own that is filled.

use resvg::tiny_skia::{IntRect, Path as Outline, PathSegment, PathStroker, Point, Rect, Transform};
use resvg::usvg::filter::Filter;
use resvg::usvg::{ClipPath, Group, LineCap, LineJoin, Mask, Node, Paint, Path, Pattern, Stroke};

use crate::Clock;

/// Bytes of the pictures that exist at one time while a file is drawn.
pub const MAX_LAYERS: f64 = 768.0 * 1024.0 * 1024.0;
/// Work of one drawing: 1 is about one pixel filled with one colour. All of it
/// took between one and four seconds where it was measured.
pub const MAX_WORK: f64 = 6e9;

/// How far outside the picture, in pixels, an outline or a layer may reach. The
/// filler of `tiny-skia` counts on places it has rounded: far out they are off
/// by more than a pixel, it panics, and its own cleaning up panics again, which
/// ends the process whatever catches the first one. Such a drawing must not
/// start. Tried with random outlines, none failed up to ten times this.
pub const MAX_REACH: f32 = 200_000.0;

/// Work for one point of an outline, and for one row that one edge crosses.
const POINT: f64 = 60.0;
const ROW: f64 = 16.0;
/// Work for two edges on the same rows, which may have to pass one another: the
/// filler keeps the edges of a row in order. Of a stroke far from all do.
const PASS: f64 = 3.0;
const STROKE_PASS: f64 = 0.5;
/// More work for each edge on a row the more there are, up to the most: they
/// are a chain that goes through all of the memory they take.
const CHAIN: f64 = 0.05;
const MAX_CHAIN: f64 = 200.0;
/// Work for one of the curves a round join or cap is made of.
const CURVE: f64 = 400.0;
const LAYER: f64 = 12.0;
/// Bytes of a pixel, and of a pixel with the mask made of it.
const PIXEL: f64 = 4.0;
const MASKED: f64 = 6.0;
/// Work for a row of the lists this count makes itself, and its bytes.
const LISTED: f64 = 4.0;
const LIST: f64 = 16.0;
/// Work for a pixel along a line that is drawn without an outline, where it is
/// level and where it is slanted. For one that is upright `ROW` is enough.
const LEVEL: f64 = 16.0;
const SLANTED: f64 = 200.0;
/// How much more that is with a paint that has a colour for each pixel.
const SHADED: f64 = 3.0;
/// Bytes of an edge in the list of the filler while that list grows: the old
/// one and the new one, which has room for twice as many.
const EDGE: f64 = 160.0;
/// Edges a stroke makes of one piece of a line with its join, of one dash with
/// its caps, and of either where joins or caps are round and made of curves.
const SHARP: f64 = 6.0;
const DASH: f64 = 4.0;
const ROUND: f64 = 16.0;
/// Points the outline of a stroke gets for each point of a curve, as a rule.
/// Where a curve is large and far out for the width of the stroke, the places
/// are too rough for `tiny-skia` to find the outline good enough, and it halves
/// the curve again and again: so many more for its size times its distance
/// from the origin by that width, up to the most.
const CURVED: f64 = 16.0;
const HALVED: f64 = 8e-8;
const MAX_HALVED: f64 = 2500.0;
/// Points an outline has for each point of a line, on both sides and with a
/// corner that has no curves.
pub(crate) const SIDES: f64 = 6.0;
/// Bytes of an outline while it grows, for each point of a line and for each
/// point more.
const LINED: f64 = 128.0;
const OUTLINED: f64 = 36.0;
/// The renderer gives up a line of more dashes than this.
const MAX_DASHES: f64 = 1_000_000.0;
/// Rows and columns of the matrix of `feConvolveMatrix`. Files have 3 or 5.
pub const MAX_MATRIX: u32 = 256;
/// Bytes of the rows a step of a filter keeps for itself, for each column: the
/// most is the blur with 13 rows of 8 bytes and two more.
const COLUMN: f64 = 128.0;
/// Pixels a step works on past the end of a row, on both sides.
const PAST: f64 = 80.0;

type Outcome = Result<(), String>;

struct Walk<'c> {
    clock: &'c Clock,
    work: f64,
    alive: f64,
    visits: u32,
    /// The outlines for the boxes of strokes are counted here already.
    boxed: bool,
}

/// The boxes of the renderer: how far a filter may reach, and what of the
/// target is seen.
#[derive(Clone, Copy)]
struct Boxes {
    most: IntRect,
    seen: IntRect,
}

fn area(r: Rect) -> f64 {
    r.width() as f64 * r.height() as f64
}

/// What of `r` is inside `bounds`.
fn fit(r: IntRect, bounds: IntRect) -> Option<IntRect> {
    IntRect::from_ltrb(
        r.left().max(bounds.left()),
        r.top().max(bounds.top()),
        r.right().min(bounds.right()),
        r.bottom().min(bounds.bottom()),
    )
}

/// The layer of a group: its box in the target, and its boxes and transform for
/// what is inside. None where the renderer draws nothing of the group.
fn layer(group: &Group, boxes: Boxes, ts: Transform) -> Option<(IntRect, Boxes, Transform)> {
    let own = group.layer_bounding_box()?.transform(ts)?;
    let place = if group.filters().is_empty() {
        let grown = IntRect::from_xywh(
            (own.x().floor() as i32).checked_sub(2)?,
            (own.y().floor() as i32).checked_sub(2)?,
            (own.width().ceil() as u32).checked_add(4)?,
            (own.height().ceil() as u32).checked_add(4)?,
        )?;
        fit(grown, boxes.seen)?
    } else {
        let whole = IntRect::from_xywh(
            own.x().floor() as i32,
            own.y().floor() as i32,
            own.width().ceil().max(1.0) as u32,
            own.height().ceil().max(1.0) as u32,
        )?;
        fit(whole, boxes.most)?
    };
    let (mut dx, mut dy) = (own.x(), own.y());
    dx -= own.x() - place.x() as f32;
    dy -= own.y() - place.y() as f32;
    let inner = Boxes {
        most: boxes.most.translate(-place.x(), -place.y())?,
        seen: IntRect::from_xywh(0, 0, place.width(), place.height())?,
    };
    Some((place, inner, Transform::from_translate(-dx, -dy).pre_concat(ts)))
}

impl Walk<'_> {
    fn spend(&mut self, work: f64) -> Outcome {
        self.work += work;
        self.visits = self.visits.wrapping_add(1);
        if self.visits.is_multiple_of(4096) {
            self.clock.check()?;
        }
        // not `>`, so that a number that is none is past the bound too
        if self.work <= MAX_WORK { Ok(()) } else { Err("SVG is past a bound: it takes too long to draw".into()) }
    }

    fn hold(&mut self, bytes: f64) -> Outcome {
        self.alive += bytes;
        if self.alive <= MAX_LAYERS { Ok(()) } else { Err("SVG is past a bound: it takes too much memory to draw".into()) }
    }

    /// Refuse a box the filler must not see.
    fn near(&self, r: Rect, ts: Transform) -> Outcome {
        if is_near(r, ts) { Ok(()) } else { Err("SVG is past a bound: something in it is too large or too far out".into()) }
    }

    fn nodes(&mut self, parent: &Group, boxes: Boxes, ts: Transform) -> Outcome {
        for node in parent.children() {
            match node {
                Node::Group(group) => self.group(group, boxes, ts)?,
                Node::Path(path) => self.path(path, boxes, ts, true)?,
                Node::Text(text) => self.group(text.flattened(), boxes, ts)?,
                Node::Image(_) => {}
            }
        }
        Ok(())
    }

    fn group(&mut self, group: &Group, boxes: Boxes, ts: Transform) -> Outcome {
        self.spend(POINT)?;
        let ts = ts.pre_concat(group.transform());
        if !group.should_isolate() {
            return self.nodes(group, boxes, ts);
        }
        let filtered = !group.filters().is_empty();
        let Some((boxes, ts, turn)) = upright(boxes, ts, filtered) else { return Ok(()) };
        let before = self.boxed;
        if !filtered && !self.boxed {
            self.boxes(group)?;
            self.boxed = true;
        }
        let Some((place, inner, ts)) = layer(group, boxes, ts) else {
            self.boxed = before;
            return Ok(());
        };
        // it is drawn into the target as a box, turned back
        self.near(place.to_rect(), turn)?;
        let pixels = area(place.to_rect());
        self.hold(pixels * PIXEL)?;
        self.spend(pixels * LAYER)?;
        self.nodes(group, inner, ts)?;
        for filter in group.filters() {
            self.filter(filter, place)?;
        }
        if let Some(clip) = group.clip_path() {
            self.clip(clip, inner.seen, ts)?;
        }
        if let Some(mask) = group.mask() {
            self.mask(mask, inner, ts)?;
        }
        self.alive -= pixels * PIXEL;
        self.boxed = before;
        Ok(())
    }

    /// The box of a layer is that of all in it, for which `usvg` makes the
    /// outline of every stroke once, one after the other.
    fn boxes(&mut self, parent: &Group) -> Outcome {
        for node in parent.children() {
            match node {
                Node::Group(group) => self.boxes(group)?,
                Node::Path(path) => {
                    if let Some(stroke) = path.stroke() {
                        self.outline(path, stroke)?;
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// The outline that `usvg` makes of a stroke for its box, in the units of
    /// the path and without the dashes.
    fn outline(&mut self, path: &Path, stroke: &Stroke) -> Outcome {
        let (line, more) = outlined(path.data(), stroke);
        self.spend((line * SIDES + more) * POINT)?;
        let held = line * LINED + more * OUTLINED;
        self.hold(held)?;
        self.alive -= held;
        Ok(())
    }

    fn filter(&mut self, filter: &Filter, place: IntRect) -> Outcome {
        use resvg::usvg::filtra_types::Primitive;
        let pixels = area(place.to_rect());
        let (width, height) = (place.width() as f64 + PAST, place.height() as f64 + PAST);
        let held = pixels * PIXEL * pictures(filter) as f64;
        self.hold(held)?;
        // each step looks through the results before it for its own
        self.spend(4.0 * (filter.nodes().len() as f64).powi(2))?;
        for node in filter.nodes() {
            // what the step needs besides its result, gone when it ends
            let mut own = width * COLUMN;
            let weight = match &node.primitive {
                // The renderer moves the element by the corner of a box that it
                // works out itself, so nobody knows here where it comes to be.
                Primitive::Image(_) => return Err("SVG is past a bound: a filter in it draws another element".into()),
                Primitive::ConvolveMatrix(m) => {
                    if m.order_x.max(m.order_y) > MAX_MATRIX {
                        return Err("SVG is past a bound: a matrix in a filter is too large".into());
                    }
                    // as many rows of four `f32` as the matrix has, each longer
                    // than the picture by its columns
                    own += m.order_y as f64 * 16.0 * (width + m.order_x as f64);
                    8.0 + 4.0 * m.kernel.len() as f64
                }
                Primitive::Turbulence(t) => 40.0 * (t.num_octaves as f64).clamp(1.0, 32.0),
                // two pictures with room on all sides: the blur writes one from
                // the other, the other step one by column and one by row
                Primitive::GaussianBlur(_) | Primitive::DropShadow(_) | Primitive::Morphology(_) => {
                    own += 2.0 * width * height * PIXEL;
                    40.0
                }
                Primitive::DiffuseLighting(_) | Primitive::SpecularLighting(_) => 60.0,
                _ => 12.0,
            };
            self.hold(own)?;
            self.spend(own + pixels * weight * (1 + node.inputs.len() / 2) as f64)?;
            self.alive -= own;
        }
        self.alive -= held;
        Ok(())
    }

    fn clip(&mut self, clip: &ClipPath, layer: IntRect, ts: Transform) -> Outcome {
        let held = area(layer.to_rect()) * MASKED;
        self.hold(held)?;
        self.spend(area(layer.to_rect()) * LAYER)?;
        self.clipping(clip.root(), layer, ts.pre_concat(clip.transform()))?;
        if let Some(more) = clip.clip_path() {
            self.clip(more, layer, ts)?;
        }
        self.alive -= held;
        Ok(())
    }

    fn clipping(&mut self, parent: &Group, layer: IntRect, ts: Transform) -> Outcome {
        self.spend(POINT)?;
        for node in parent.children() {
            match node {
                Node::Path(path) => self.path(path, Boxes { most: layer, seen: layer }, ts, false)?,
                Node::Text(text) => self.clipping(text.flattened(), layer, ts)?,
                Node::Group(group) => {
                    let ts = ts.pre_concat(group.transform());
                    if let Some(clip) = group.clip_path() {
                        let held = area(layer.to_rect()) * PIXEL;
                        self.hold(held)?;
                        self.spend(area(layer.to_rect()) * LAYER)?;
                        self.clipping(group, layer, ts)?;
                        self.clip(clip, layer, ts)?;
                        self.alive -= held;
                    } else {
                        self.clipping(group, layer, ts)?;
                    }
                }
                Node::Image(_) => {}
            }
        }
        Ok(())
    }

    fn mask(&mut self, mask: &Mask, boxes: Boxes, ts: Transform) -> Outcome {
        if !mask.root().has_children() {
            return Ok(());
        }
        self.near(mask.rect().to_rect(), ts)?;
        let pixels = area(boxes.seen.to_rect());
        let held = pixels * MASKED;
        self.hold(held)?;
        self.spend(pixels * LAYER)?;
        // what is in here is in no box of the groups around
        let before = std::mem::take(&mut self.boxed);
        self.nodes(mask.root(), boxes, ts)?;
        self.boxed = before;
        if let Some(more) = mask.mask() {
            self.mask(more, boxes, ts)?;
        }
        self.alive -= held;
        Ok(())
    }

    fn path(&mut self, path: &Path, boxes: Boxes, ts: Transform, strokes: bool) -> Outcome {
        self.spend(POINT)?;
        if !path.is_visible() {
            return Ok(());
        }
        let stroke = path.stroke().filter(|_| strokes);
        // with the points a curve is only drawn towards, which the filler sees too
        self.near(path.data().bounds(), ts)?;
        let around = match stroke {
            Some(stroke) => {
                let around = self.reach(path, stroke, ts)?;
                self.near(around, ts)?;
                Some(around)
            }
            None => path.bounding_box(),
        };
        let seen = around.and_then(|b| b.transform(ts)).and_then(|b| {
            // a line without a width of its own still marks a pixel
            Rect::from_ltrb(b.left() - 1.0, b.top() - 1.0, b.right() + 1.0, b.bottom() + 1.0)?.intersect(&boxes.seen.to_rect())
        });
        let pixels = seen.map_or(0.0, area);
        let height = boxes.seen.height() as f32;
        let line = self.measure(path.data(), ts, boxes.seen, None)?;
        let edges = line.points * POINT + line.rows * ROW;
        if let Some(fill) = path.fill() {
            self.spend(edges + line.pairs * PASS + line.chain)?;
            // One outline is filled at a time. A curve is up to three edges, for
            // the three points it has here.
            self.hold(line.points * EDGE)?;
            self.alive -= line.points * EDGE;
            self.paint(fill.paint(), pixels, boxes, ts)?;
        }
        if let Some(stroke) = stroke {
            let (sx, sy) = ts.get_scale();
            let width = (stroke.width().get() * sx.max(sy)).clamp(1.0, height) as f64;
            // dashes for each unit of the line
            let mut rate = 0.0;
            if let Some(list) = stroke.dasharray() {
                let round: f64 = list.iter().map(|d| *d as f64).sum();
                if round > 0.0 && line.length > 0.0 {
                    rate = (list.len() as f64 / 2.0 / round).min(MAX_DASHES / line.length);
                }
            }
            let (pieces, dashes) = (line.points, line.length * rate);
            let round = is_round(stroke);
            // The renderer draws a line this thin as it is, without an outline.
            // The rule and the length of a slanted side are those it has.
            let long = |x: f32, y: f32| {
                let (x, y) = (x.abs() * stroke.width().get(), y.abs() * stroke.width().get());
                x.max(y) + x.min(y) / 2.0
            };
            let hair = long(ts.sx, ts.ky).max(long(ts.kx, ts.sy)) <= 1.0 && path.rendering_mode().use_shape_antialiasing();
            let more = if hair { 0.0 } else { halved(path.data(), stroke.width().get(), sx.max(sy)).1 };
            // Two edges for each curve, and the sides. Dashes are cut out of the
            // line first, which may make other corners than it has.
            let edges_of = |curves: f64| ROUND.max(2.0 * curves + 2.0);
            let scale = if stroke.dasharray().is_none() { Some(PathStroker::compute_resolution_scale(&ts)) } else { None };
            let (made, bent) = if hair {
                (0.0, 0.0)
            } else if round {
                let made = corners(path.data(), stroke, scale, edges_of) + dashes * edges_of(turn(stroke.width().get(), farthest(path.data())));
                (made, made)
            } else {
                let bent = corners(path.data(), stroke, scale, |curves| 2.0 * curves);
                (pieces * SHARP + dashes * DASH + bent, bent)
            };
            let over = if hair {
                line.steps * if matches!(stroke.paint(), Paint::Color(_)) { 1.0 } else { SHADED }
            } else {
                let both = self.measure(path.data(), ts, boxes.seen, Some((width, rate)))?;
                both.pairs * STROKE_PASS + both.chain + more * CURVE
            };
            // both sides of the line, and a join or a cap at every point of it
            self.spend(4.0 * edges + (pieces + dashes) * (4.0 * POINT + width * ROW) + over)?;
            self.spend(bent * CURVE)?;
            let held = (made + more) * EDGE;
            self.hold(held)?;
            self.alive -= held;
            self.paint(stroke.paint(), pixels, boxes, ts)?;
        }
        Ok(())
    }

    fn paint(&mut self, paint: &Paint, pixels: f64, boxes: Boxes, ts: Transform) -> Outcome {
        match paint {
            Paint::Color(_) => self.spend(pixels),
            Paint::LinearGradient(g) => self.spend(pixels * 8.0 + g.stops().len() as f64 * POINT * 256.0),
            Paint::RadialGradient(g) => self.spend(pixels * 12.0 + g.stops().len() as f64 * POINT * 256.0),
            Paint::Pattern(pattern) => {
                self.spend(pixels * 40.0)?;
                self.pattern(pattern, boxes, ts)
            }
        }
    }

    fn pattern(&mut self, pattern: &Pattern, boxes: Boxes, ts: Transform) -> Outcome {
        let (sx, sy) = ts.pre_concat(pattern.transform()).get_scale();
        let tile = pattern.rect();
        let (width, height) = ((tile.width() * sx).round() as u32, (tile.height() * sy).round() as u32);
        // the renderer asks for the memory first and for the box after that
        let held = width as f64 * height as f64 * PIXEL;
        self.hold(held)?;
        self.spend(held)?;
        let Some(seen) = IntRect::from_xywh(0, 0, width, height) else { return Ok(()) };
        let ts = Transform::from_scale(width as f32 / tile.width(), height as f32 / tile.height());
        // what is in here is in no box of the groups around
        let before = std::mem::take(&mut self.boxed);
        self.nodes(pattern.root(), Boxes { most: boxes.most, seen }, ts)?;
        self.boxed = before;
        self.alive -= held;
        Ok(())
    }

    /// How far the outline of a stroke goes. The most it can be is the box of
    /// the line with the longest corner on every side. A miter limit that is far
    /// larger than any corner needs makes that too much, and then it is the
    /// outline that `usvg` makes of the stroke; where it can make none it has
    /// the box of the line alone, which says nothing.
    fn reach(&mut self, path: &Path, stroke: &Stroke, ts: Transform) -> Result<Rect, String> {
        let line = path.data().bounds();
        let corner = match stroke.linejoin() {
            LineJoin::Miter | LineJoin::MiterClip => stroke.miterlimit().get().max(1.5),
            _ => 1.5,
        };
        let more = stroke.width().get() / 2.0 * corner;
        let most = Rect::from_ltrb(line.left() - more, line.top() - more, line.right() + more, line.bottom() + more);
        let far = Rect::from_xywh(f32::MAX / 4.0, 0.0, 0.0, 0.0).unwrap_or(line);
        Ok(match most {
            Some(most) if is_near(most, ts) => most,
            _ => {
                self.outline(path, stroke)?;
                path.stroke_bounding_box().filter(|b| Some(*b) != path.bounding_box()).unwrap_or(far)
            }
        })
    }

    /// What there is to fill of an outline on a target of the size of `seen`, or
    /// with the width and the number of dashes for each unit of length what there
    /// is of its stroke.
    fn measure(&mut self, outline: &Outline, ts: Transform, seen: IntRect, stroke: Option<(f64, f64)>) -> Result<Line, String> {
        let (width, height) = (seen.width() as f32, seen.height() as f32);
        let (first, last) = rows_of(outline.bounds(), ts, height, stroke.map_or(0.0, |(width, _)| width as f32 / 2.0));
        let count = (last - first + 2) as f64;
        self.spend(count * LISTED)?;
        self.hold(count * LIST)?;
        let mut rows = Rows { first, last, on: vec![0.0; last - first + 2], begin: vec![0.0; last - first + 2] };
        let line = walk(outline, ts, (width, height), stroke, &mut rows);
        self.alive -= count * LIST;
        Ok(line)
    }
}

/// The first and the last row of the target that a box can be on with `half`
/// around it, and one more on both sides for the rounding.
pub(crate) fn rows_of(bounds: Rect, ts: Transform, height: f32, half: f32) -> (usize, usize) {
    let (top, end) = bounds.transform(ts).map_or((0.0, height), |b| (b.top() - half - 1.0, b.bottom() + half + 1.0));
    (top.clamp(0.0, height) as usize, end.clamp(0.0, height) as usize)
}

fn is_round(stroke: &Stroke) -> bool {
    stroke.linecap() == LineCap::Round || stroke.linejoin() == LineJoin::Round
}

/// Curves of half a circle in the outline of a stroke this wide: `tiny-skia`
/// takes twice as many until they are a quarter of a unit from the circle. `far`
/// is how far from the origin that is, where the places are rounded.
fn turn(width: f32, far: f32) -> f64 {
    let (mut curves, mut error) = (4.0, (width * 0.0304 + far * 2.2e-8) / 4.0);
    while error > 0.25 && curves < 32.0 {
        curves *= 2.0;
        error /= 4.0;
    }
    curves
}

/// Curves of a round corner of a line that goes straight back. The rounding may
/// leave a rest of the half circle, for which there is one more arc of two.
fn back(width: f32, far: f32) -> f64 {
    turn(width, far) + 2.0
}

/// The largest number of a place in an outline.
fn farthest(outline: &Outline) -> f32 {
    let b = outline.bounds();
    [b.left(), b.top(), b.right(), b.bottom()].iter().fold(0.0, |far, v| far.max(v.abs()))
}

/// The points of a line, and the most there are besides in the outline that
/// `usvg` makes of its stroke.
pub(crate) fn outlined(outline: &Outline, stroke: &Stroke) -> (f64, f64) {
    let (curved, halved) = halved(outline, stroke.width().get(), 1.0);
    // a curve has two points
    let turns = corners(outline, stroke, Some(1.0), |curves| 2.0 * curves);
    (outline.points().len() as f64, turns + curved * CURVED + halved)
}

/// Curves of a round corner between two directions, the most there are.
/// `tiny-skia` makes one arc of up to a quarter of a circle and two of more, and
/// takes twice as many curves for an arc until its error, which it works out the
/// same way, is a quarter of a unit: a line that turns a little needs two.
fn bend(a: Point, b: Point, at: Point, width: f32) -> f64 {
    let out = at.x.abs().max(at.y.abs());
    let dot = |a: Point, b: Point| a.x as f64 * b.x as f64 + a.y as f64 * b.y as f64;
    let cos = dot(a, b) / (dot(a, a) * dot(b, b)).sqrt();
    // so near a quarter the rounding decides which it is
    if cos.is_nan() || cos <= 0.001 {
        return if cos > -0.999 { turn(width, out) } else { back(width, out) };
    }
    let weight = ((1.0 + cos.min(1.0)) / 2.0).sqrt();
    // how far the corner of the arc is from its middle, and its rounded place
    let far = width as f64 * (1.0 / weight - weight) + 5e-7 * out as f64;
    let (mut curves, mut error) = (2.0, (1.0 - weight) / (4.0 * (1.0 + weight)) * far / 4.0);
    while error > 0.25 && curves < 16.0 {
        curves *= 2.0;
        error /= 4.0;
    }
    curves
}

/// The two directions a piece of a line may begin or end with: `tiny-skia`
/// makes a line of a curve that is nearly one, and nobody knows here of which.
#[derive(Clone, Copy)]
struct Way(Point, Point);

/// Curves of the corner between two directions, the sharpest there may be.
fn between(from: Option<Way>, to: Option<Way>, at: Point, width: f32) -> f64 {
    let (Some(from), Some(to)) = (from, to) else { return back(width, at.x.abs().max(at.y.abs())) };
    let most = bend(from.0, to.0, at, width);
    if from.0 == from.1 && to.0 == to.1 {
        return most;
    }
    most.max(bend(from.0, to.1, at, width)).max(bend(from.1, to.0, at, width)).max(bend(from.1, to.1, at, width))
}

/// What a stroke makes of a curve besides its two sides.
enum Shape {
    /// All in one line and back in it: lines with round corners, whatever
    /// corners the stroke has.
    Folded,
    /// Nearly a line, which it may become, with corners it hardly has.
    Flat,
    /// Its first and its last side cross: there may be a circle at a cusp.
    Crossed,
    Bent,
}

fn shape([a, b, c, d]: [Point; 4]) -> Shape {
    let way = |a: Point, b: Point| ((b.x - a.x) as f64, (b.y - a.y) as f64);
    let cross = |a: (f64, f64), b: (f64, f64)| a.0 * b.1 - a.1 * b.0;
    let dot = |a: (f64, f64), b: (f64, f64)| a.0 * b.0 + a.1 * b.1;
    let pairs = |[a, b, c]: [(f64, f64); 3]| [(a, b), (b, c), (a, c)];
    let (ways, steps) = ([way(a, b), way(a, c), way(a, d)], [way(a, b), way(b, c), way(c, d)]);
    let size = ways.iter().fold(0.0f64, |size, way| size.max(way.0.abs()).max(way.1.abs()));
    // its own limit is three thousandths of the size for a place beside the line
    let flat = |list| pairs(list).iter().all(|(a, b)| cross(*a, *b).abs() <= 0.018 * size * size);
    if flat(ways) && flat(steps) {
        // a step without a length has no direction and makes no corner
        let turns = |(a, b): &((f64, f64), (f64, f64))| dot(*a, *b) < 0.97 * (dot(*a, *a) * dot(*b, *b)).sqrt();
        return if pairs(steps).iter().any(turns) { Shape::Folded } else { Shape::Flat };
    }
    let sides = |line, a, b| cross(line, a) * cross(line, b) < 0.0;
    if sides(way(c, d), way(c, a), way(c, b)) && sides(way(a, b), way(a, c), way(a, d)) { Shape::Crossed } else { Shape::Bent }
}

/// What `each` makes of the curves of every round corner and end of a stroke,
/// added up, one of them for each point of the line. The lines go where `stroke`
/// of `tiny-skia` has them, for an outline that is made for `scale` pixels to a
/// unit. Without a scale no corner is known, and each counts as the sharpest
/// there can be; so does all in a figure after a piece that is too short to say
/// which way it goes.
pub(crate) fn corners(outline: &Outline, stroke: &Stroke, scale: Option<f32>, each: impl Fn(f64) -> f64) -> f64 {
    let width = stroke.width().get();
    let (full, joined, butt) = (turn(width, farthest(outline)), stroke.linejoin() == LineJoin::Round, stroke.linecap() == LineCap::Butt);
    let end = if stroke.linecap() == LineCap::Round { full } else { 0.0 };
    let corner = |known: bool, from, to, at| match (joined, known) {
        (false, _) => 0.0,
        (true, true) => between(from, to, at, width),
        (true, false) => back(width, farthest(outline)),
    };
    // it passes over a step as short as this
    let short = 1.0 / 4096.0 / (scale.unwrap_or(1.0) * 4.0);
    let within = |way: Point, length: f32| way.x.abs() <= length && way.y.abs() <= length;
    let mut sum = 0.0;
    let (mut at, mut start) = (Point::zero(), Point::zero());
    // The directions of the first and the last piece of a figure, and its
    // pieces. After a curve that may be a line it may be `short` from `at`.
    let (mut first, mut last, mut pieces, mut loose) = (None, None, 0u32, false);
    let mut known = scale.is_some();
    for piece in outline.segments() {
        let (p, close) = match piece {
            PathSegment::MoveTo(p) => {
                sum += if pieces > 0 { 2.0 * each(end) } else { 0.0 };
                (at, start) = (p, p);
                (first, last, pieces, loose, known) = (None, None, 0, false, scale.is_some());
                continue;
            }
            PathSegment::LineTo(p) => (p, false),
            PathSegment::Close => (start, true),
            PathSegment::QuadTo(..) | PathSegment::CubicTo(..) => {
                let (points, more) = match piece {
                    PathSegment::QuadTo(a, p) => ([at, a, p, p], 1.0),
                    PathSegment::CubicTo(a, b, p) => ([at, a, b, p], 2.0),
                    _ => unreachable!("a curve"),
                };
                let [_, a, b, p] = points;
                if a == at && b == at && p == at && (butt || pieces > 0) {
                    sum += (1.0 + more) * each(0.0);
                    continue;
                }
                known &= !points.iter().all(|p| within(*p - at, 64.0 * short));
                let from = [a, b, p].into_iter().find(|p| *p != at).unwrap_or(at) - at;
                let to = p - [b, a, at].into_iter().find(|b| *b != p).unwrap_or(p);
                known &= !(loose && within(from, 64.0 * short));
                let shape = shape(points);
                let flat = matches!(shape, Shape::Flat);
                let (from, to) = if flat { (Way(from, p - at), Way(to, p - at)) } else { (Way(from, from), Way(to, to)) };
                let inside = match shape {
                    Shape::Folded | Shape::Crossed => full,
                    Shape::Flat if joined => between(Some(from), Some(to), at, width),
                    _ => 0.0,
                };
                known &= !matches!(shape, Shape::Folded);
                sum += each(if pieces > 0 { corner(known, last, Some(from), at) } else { 0.0 }) + more * each(inside);
                if pieces == 0 {
                    first = Some(from);
                }
                (at, last, pieces, loose) = (p, Some(to), pieces + 1, loose || flat);
                continue;
            }
        };
        let way = p - at;
        if within(way, short) && (butt || pieces > 0) {
            sum += if close && p == at { 0.0 } else { each(0.0) };
        } else {
            known &= !(loose && within(way, 64.0 * short));
            // the direction of a first step without a length is made up
            let way = Some(Way(way, way)).filter(|_| !within(way, short));
            sum += each(if pieces > 0 { corner(known, last, way, at) } else { 0.0 });
            known &= way.is_some() || p == at;
            if pieces == 0 {
                first = way;
            }
            (at, last, pieces) = (p, way, pieces + 1);
        }
        if close {
            sum += each(corner(known, last, first, at));
            // a figure with hardly a length has two ends all the same
            if first.is_none() {
                sum += 2.0 * each(end);
            }
            (at, first, last, pieces, loose, known) = (start, None, None, 0, false, scale.is_some());
        }
    }
    sum + if pieces > 0 { 2.0 * each(end) } else { 0.0 }
}

/// The points of an outline that are of curves, and how many more their stroke
/// gets by `HALVED` when it is made for `scale` pixels to a unit.
fn halved(outline: &Outline, width: f32, scale: f32) -> (f64, f64) {
    let (mut curved, mut more) = (0.0, 0.0);
    let (mut at, mut start) = (Point::zero(), Point::zero());
    for piece in outline.segments() {
        let (points, count): ([Point; 3], usize) = match piece {
            PathSegment::MoveTo(p) => {
                (at, start) = (p, p);
                continue;
            }
            PathSegment::LineTo(p) => {
                at = p;
                continue;
            }
            PathSegment::Close => {
                at = start;
                continue;
            }
            PathSegment::QuadTo(a, p) => ([a, p, p], 2),
            PathSegment::CubicTo(a, b, p) => ([a, b, p], 3),
        };
        let (mut size, mut out) = (0.0f32, at.x.abs().max(at.y.abs()));
        for p in points {
            size = size.max((p.x - at.x).abs()).max((p.y - at.y).abs());
            out = out.max(p.x.abs()).max(p.y.abs());
        }
        curved += count as f64;
        more += count as f64 * (HALVED * size as f64 * out as f64 * scale as f64 / width as f64).min(MAX_HALVED);
        at = points[2];
    }
    (curved, more)
}

/// The most pictures of the size of the layer that a filter has at one time.
fn pictures(filter: &Filter) -> usize {
    use resvg::usvg::filtra_types::{Input, Primitive};
    let nodes = filter.nodes();
    // The last step that reads a result, and whether there are more: then they
    // may want it in different colour spaces, and it is there twice.
    let mut ends: Vec<(usize, u32)> = (0..nodes.len()).map(|n| (n, 0)).collect();
    let (mut alpha, mut shadow) = (false, false);
    for (n, node) in nodes.iter().enumerate() {
        shadow |= matches!(node.primitive, Primitive::DropShadow(_));
        for input in node.inputs.iter() {
            match input {
                Input::Result(of) => {
                    if let Some(end) = ends.get_mut(*of) {
                        *end = (end.0.max(n), end.1 + 1);
                    }
                }
                Input::SourceAlpha => alpha = true,
                Input::SourceGraphic => {}
            }
        }
    }
    let mut ending = vec![0usize; nodes.len()];
    let (mut now, mut most) = (0usize, 0usize);
    for (n, (end, readers)) in ends.iter().enumerate() {
        let copies = if *readers > 1 { 2 } else { 1 };
        ending[*end] += copies;
        now += copies;
        most = most.max(now);
        now -= ending[n];
    }
    // The element itself is the layer. Besides: the element, a result that is
    // read once and the last result, each turned into another colour space, the
    // alpha in both, and the three that a shadow goes through.
    most + 3 + if alpha { 2 } else { 0 } + if shadow { 3 } else { 0 }
}

/// A filter is worked out without the turn and the slant of its group: the
/// boxes and the transform of that, and the transform back.
fn upright(boxes: Boxes, ts: Transform, filtered: bool) -> Option<(Boxes, Transform, Transform)> {
    let turn = if filtered {
        let sx = ts.sx.hypot(ts.ky);
        let sy = ts.kx.hypot(ts.sy);
        Transform::from_row(ts.sx / sx, ts.ky / sx, ts.kx / sy, ts.sy / sy, 0.0, 0.0)
    } else {
        Transform::identity()
    };
    let back = turn.invert()?;
    let upright = |b: IntRect| b.to_rect().transform(back)?.round_out();
    Some((Boxes { most: upright(boxes.most)?, seen: upright(boxes.seen)? }, back.pre_concat(ts), turn))
}

/// Whether all of a box is within `MAX_REACH`. A number that is none is not.
fn is_near(r: Rect, ts: Transform) -> bool {
    r.transform(ts).is_some_and(|r| [r.left(), r.top(), r.right(), r.bottom()].iter().all(|v| v.abs() <= MAX_REACH))
}

struct Line {
    points: f64,
    /// Pixel rows its pieces cross, each piece at most the whole height.
    rows: f64,
    /// The work of `LEVEL` and `SLANTED` where it is drawn without an outline.
    steps: f64,
    /// In its own units.
    length: f64,
    /// Pairs of edges that are on the same row somewhere.
    pairs: f64,
    /// The work of `CHAIN` on all rows.
    chain: f64,
}

/// How many edges are on each row of the target from `first` to `last`, and how
/// many begin there, as the difference to the row before.
struct Rows {
    first: usize,
    last: usize,
    on: Vec<f64>,
    begin: Vec<f64>,
}

impl Rows {
    /// `on` edges on each row from `low` to `high`, and `begin` that begin on
    /// each row from `low` to `last`.
    fn add(&mut self, low: usize, high: usize, last: usize, on: f64, begin: f64) {
        let place = |row: usize| row.clamp(self.first, self.last) - self.first;
        let (low, high, last) = (place(low), place(high), place(last));
        self.on[low] += on;
        self.on[high + 1] -= on;
        self.begin[low] += begin;
        self.begin[last + 1] -= begin;
    }

    /// `Line::pairs`, each at the row where the second one begins, and
    /// `Line::chain`.
    fn sum(&self) -> (f64, f64) {
        let (mut on, mut begin, mut pairs, mut chain) = (0.0, 0.0, 0.0, 0.0);
        for (o, b) in self.on.iter().zip(&self.begin) {
            on += o;
            begin += b;
            pairs += on * begin;
            chain += on * (on * CHAIN).min(MAX_CHAIN);
        }
        (pairs, chain)
    }
}

/// `Walk::measure`, with the lists for it.
fn walk(outline: &Outline, ts: Transform, (width, height): (f32, f32), stroke: Option<(f64, f64)>, rows: &mut Rows) -> Line {
    let mut line = Line { points: 0.0, rows: 0.0, steps: 0.0, length: 0.0, pairs: 0.0, chain: 0.0 };
    let place = |p: Point| p.x * ts.ky + p.y * ts.sy + ts.ty;
    let across = |p: Point| p.x * ts.sx + p.y * ts.kx + ts.tx;
    let half = stroke.map_or(0.0, |(width, _)| width as f32 / 2.0);
    let mut to = |from: Point, p: Point, ends: bool| {
        let length = (p.x - from.x).hypot(p.y - from.y) as f64;
        line.points += 1.0;
        line.length += length;
        let (a, b) = (place(from), place(p));
        let (top, end) = (a.min(b) - half, a.max(b) + half);
        // not `<`, so that a number that is none counts
        if end < 0.0 || top > height {
            return;
        }
        let (top, end) = (top.clamp(0.0, height), end.clamp(0.0, height));
        line.rows += (end - top) as f64;
        let (c, d) = (across(from), across(p));
        let columns = c.max(d).clamp(0.0, width) - c.min(d).clamp(0.0, width);
        // the renderer has 64 places in a pixel
        line.steps += if (a - b).abs() * 64.0 < 1.0 {
            columns as f64 * LEVEL
        } else if (c - d).abs() * 64.0 < 1.0 {
            0.0
        } else {
            columns.max(end - top) as f64 * SLANTED
        };
        let (low, high) = (top as usize, end as usize);
        match stroke {
            None => rows.add(low, high, low, 1.0, 1.0),
            Some((width, rate)) => {
                // Two sides, and two edges as long as the line is wide for each
                // dash and for the join at the end, anywhere along it.
                let all = (high - low + 1) as f64;
                let ends = 2.0 * (if ends { 1.0 } else { 0.0 } + length * rate);
                rows.add(low, high, high, 2.0 + ends * (width / all).min(1.0), (2.0 + ends) / all);
            }
        }
    };
    let (mut at, mut start) = (Point::zero(), Point::zero());
    for piece in outline.segments() {
        let (points, more): ([Point; 3], usize) = match piece {
            // a figure that is left open is filled as if it were closed
            PathSegment::MoveTo(p) => {
                to(at, start, true);
                (at, start) = (p, p);
                continue;
            }
            PathSegment::LineTo(p) => ([p; 3], 1),
            PathSegment::QuadTo(a, p) => ([a, p, p], 2),
            PathSegment::CubicTo(a, b, p) => ([a, b, p], 3),
            PathSegment::Close => ([start; 3], 1),
        };
        for (n, p) in points[..more].iter().enumerate() {
            to(at, *p, n + 1 == more);
            at = *p;
        }
    }
    to(at, start, true);
    (line.pairs, line.chain) = rows.sum();
    line
}

/// Refuse what is past a bound when `root` is drawn on `width` times `height`
/// pixels.
pub fn check(root: &Group, ts: Transform, width: u32, height: u32, clock: &Clock) -> Outcome {
    let mut walk = Walk { clock, work: 0.0, alive: 0.0, visits: 0, boxed: false };
    let seen = IntRect::from_xywh(0, 0, width, height);
    let most = IntRect::from_xywh(-2 * width as i32, -2 * height as i32, 5 * width, 5 * height);
    match (seen, most) {
        (Some(seen), Some(most)) => walk.nodes(root, Boxes { most, seen }, ts),
        _ => Ok(()),
    }
}

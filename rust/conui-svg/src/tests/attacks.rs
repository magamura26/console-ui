//! Files made to end the process, to fill the memory or to keep the drawing
//! thread busy. Every refusal here comes from counted work, never from the
//! clock, so none of these tests depends on the machine or on its load.

use super::*;

const NINE: &str = r#"width="9" height="9""#;

/// The refusal of a file with this inside, which must name a bound.
#[track_caller]
fn bound(inner: &str) -> String {
    let answer = refused(&svg(NINE, inner));
    assert!(answer.starts_with("SVG is past a bound: "), "{answer}");
    answer
}

fn fine(inner: &str) {
    own(&svg(NINE, inner)).unwrap();
}

// ---- deep inside one another

/// `levels` elements, each of which needs the one before it, with the one that
/// needs nothing first in the file, and a use of the last.
fn inside_out(kind: &str, levels: usize) -> String {
    let level = |n: usize| {
        let below = n.checked_sub(1);
        let says = |what: &str| below.map_or(String::new(), |b| format!(r##" {what}="url(#e{b})""##));
        match kind {
            "clip path" => format!(r#"<clipPath id="e{n}"><rect width="9" height="9"{}/></clipPath>"#, says("clip-path")),
            "clip path of a clip path" => format!(r#"<clipPath id="e{n}"{}><rect width="9" height="9"/></clipPath>"#, says("clip-path")),
            "box clip path" => format!(
                r#"<clipPath id="e{n}" clipPathUnits="objectBoundingBox"><rect width="1" height="1"{}/></clipPath>"#,
                says("clip-path")
            ),
            "mask" => format!(r#"<mask id="e{n}"><rect width="9" height="9" fill="red"{}/></mask>"#, says("mask")),
            "mask of a mask" => format!(r#"<mask id="e{n}"{}><rect width="9" height="9" fill="red"/></mask>"#, says("mask")),
            "pattern" => format!(
                r#"<pattern id="e{n}" width="1" height="1" patternUnits="userSpaceOnUse"><rect width="9" height="9"{}/></pattern>"#,
                says("fill")
            ),
            "marker" => format!(
                r#"<marker id="e{n}" markerWidth="9" markerHeight="9"><path d="M0 0L5 5"{}/></marker>"#,
                says("marker-end")
            ),
            "use" => {
                let used = below.map_or(String::new(), |b| format!(r##"<use href="#e{b}"/>"##));
                format!(r#"<g id="e{n}">{used}</g>"#)
            }
            "filter" => {
                let used = below.map_or("<feFlood/>".to_string(), |b| format!(r##"<feImage href="#r{b}"/>"##));
                format!(r##"<filter id="e{n}">{used}</filter><rect id="r{n}" width="9" height="9" filter="url(#e{n})"/>"##)
            }
            "gradient" => {
                let used = below.map_or(String::new(), |b| format!(r##" href="#e{b}""##));
                format!(r#"<linearGradient id="e{n}"{used}><title/></linearGradient>"#)
            }
            _ => unreachable!(),
        }
    };
    let last = levels - 1;
    let user = match kind {
        "clip path" | "clip path of a clip path" | "box clip path" => format!(r##"<rect width="9" height="9" clip-path="url(#e{last})"/>"##),
        "mask" | "mask of a mask" => format!(r##"<rect width="9" height="9" mask="url(#e{last})"/>"##),
        "pattern" | "gradient" => format!(r##"<rect width="9" height="9" fill="url(#e{last})"/>"##),
        "marker" => format!(r##"<path d="M0 0L5 5" marker-end="url(#e{last})"/>"##),
        "use" => format!(r##"<use href="#e{last}"/>"##),
        _ => String::new(),
    };
    (0..levels).map(level).collect::<String>() + &user
}

const KINDS: [&str; 10] = [
    "clip path",
    "clip path of a clip path",
    "box clip path",
    "mask",
    "mask of a mask",
    "pattern",
    "marker",
    "use",
    "filter",
    "gradient",
];

#[test]
fn depth_counts_the_same_whichever_end_of_a_chain_comes_first() {
    for kind in KINDS {
        for levels in [MAX_DEPTH + 1, 20_000] {
            assert!(bound(&inside_out(kind, levels)).contains("too deep"), "{kind} {levels}");
        }
    }
}

#[test]
fn a_chain_as_deep_as_the_bound_is_worked_on_with_a_stack_to_spare() {
    // A quarter of the stack a drawing has, and all of the way through: the
    // tree, its cost, the drawing, and the tree given back.
    for kind in KINDS {
        // the deepest that passes the bound
        let levels = (2..MAX_DEPTH).rev().find(|n| check_only(&svg(NINE, &inside_out(kind, *n))).is_ok()).unwrap();
        assert!(levels >= MAX_DEPTH / 3 - 2, "{kind} {levels}");
        let text = svg(NINE, &inside_out(kind, levels));
        let answer = on_a_stack_of(STACK / 4, &text);
        if let Err(why) = answer {
            assert!(why.contains("past a bound") || why.contains("draws another element"), "{kind}: {why}");
        }
    }
}

/// The checks before `usvg` alone.
fn check_only(text: &str) -> Result<(), String> {
    check::text(text, &Clock(None))?;
    let options = roxmltree::ParsingOptions { allow_dtd: true, nodes_limit: MAX_NODES, entity_resolver: None };
    let xml = roxmltree::Document::parse_with_options(text, options).unwrap();
    check::document(&xml, &Clock(None))
}

#[test]
fn a_style_sheet_does_not_go_deeper_than_the_stack() {
    // comments in a selector: one call for each in the parser of style sheets
    let comments = format!("<style>a{}{{fill:red}}</style>", "/**/".repeat(1_500_000));
    assert!(bound(&comments).contains("style sheet"));
    let comments = format!("<style>a{}{{fill:red}}</style>", " /**/".repeat(1_500_000));
    assert!(bound(&comments).contains("style sheet"));
    // and one call for each neighbour while it looks for a match
    let row = format!("<style>{}a{{fill:red}}</style>{}", "a+".repeat(200_000), "<a/>".repeat(200_001));
    assert!(bound(&row).contains("style sheet"));
    // some of both is an ordinary thing
    fine(&format!("<style>{}a+a+a{{fill:red}}</style>{}", "/* x */ ".repeat(500), "<a/>".repeat(500)));
}

// ---- memory

#[test]
fn the_length_of_what_a_style_sheet_says_counts_for_every_element_it_meets() {
    let long = "x".repeat(4_000_000);
    for name in ["font-family", "clip-path", "flood-color", "font-variation-settings"] {
        let text = format!("<style>*{{{name}:{long}}}</style>{}", "<g/>".repeat(20_000));
        assert!(bound(&text).contains("grow too large"), "{name}");
    }
    // the same in short, many times
    let many: String = (0..20_000).map(|_| "font-family:x;").collect();
    assert!(refused(&svg(NINE, &format!("<style>*{{{many}}}</style>{}", "<g/>".repeat(20_000)))).contains("past a bound"));
}

#[test]
fn declarations_are_counted_for_every_selector_of_their_rule() {
    // the parser of style sheets copies all of them for each selector
    let rule = format!("a{}{{{}}}", ",a".repeat(1_000_000), "a:b;".repeat(500_000));
    assert!(bound(&format!("<style>{rule}</style>")).contains("style sheet"));
    // also where a string or a comment hides a brace
    let rule = format!("a{},[b='}}']{{{}}}", ",a".repeat(1_000_000), "a:b;".repeat(500_000));
    assert!(bound(&format!("<style>{rule}</style>")).contains("style sheet"));
    let rule = format!("a{},/*}}*/a{{{}}}", ",a".repeat(1_000_000), "a:b;".repeat(500_000));
    assert!(bound(&format!("<style>{rule}</style>")).contains("style sheet"));
    // an ordinary large one
    let sheet: String = (0..3000).map(|n| format!(".a{n},.b{n}{{fill:#123456;stroke:none;font-family:'A',\"B\"}}\n")).collect();
    fine(&format!("<style>{sheet}</style><rect class='a7'/>"));
}

#[test]
fn a_font_inside_a_style_sheet_is_no_reason_to_refuse() {
    let font = "AbC/+9".repeat(500_000);
    for quote in ["", "'", "\""] {
        fine(&format!(
            "<style>@font-face{{font-family:X;src:url({quote}data:font/woff2;base64,{font}{quote})}} .a{{fill:red}}</style><rect class='a'/>"
        ));
    }
}

#[test]
fn a_long_value_that_is_inherited_counts_for_every_shape_below() {
    let shapes = |n: usize| r#"<path d="M0 0h1"/>"#.repeat(n);
    let dashes = format!(r#"<g stroke="red" stroke-dasharray="{}">{}</g>"#, "1 ".repeat(1_500_000), shapes(20_000));
    assert!(bound(&dashes).contains("inherit"));
    // from a style sheet, from a style, and through a `use`
    let dash = "1,".repeat(100_000);
    let short = "1,".repeat(4000);
    assert!(bound(&format!("<style>#a{{stroke-dasharray:{short}1}}</style><g id='a' stroke='red'>{}</g>", shapes(20_000))).contains("inherit"));
    assert!(bound(&format!("<g style='stroke:red;stroke-dasharray:{short}1'>{}</g>", shapes(20_000))).contains("inherit"));
    let used = format!(r##"<g id="s">{}</g><use href="#s" stroke="red" stroke-dasharray="{dash}1"/>"##, shapes(5000));
    assert!(bound(&used).contains("inherit"));
    // a name space of its own does not hide what `usvg` still sees
    let hidden = format!(
        r#"<g stroke="red" stroke-dasharray="{dash}1" xmlns:x="y"><g x:stroke-dasharray="1" stroke-dasharray="inherit">{}</g></g>"#,
        shapes(5000)
    );
    assert!(bound(&hidden).contains("inherit"));
    let letters = format!("<text>{}</text>", "<tspan>a</tspan>".repeat(1000));
    let long = "1, ".repeat(200_000);
    for name in ["font-family", "font-variation-settings", "stroke-dasharray"] {
        assert!(bound(&format!(r#"<g {name}="{long}">{letters}</g>"#)).contains("inherit"), "{name}");
    }
    // of these the first word tells `usvg` enough, or all of it is read once
    let (long, letters) = ("1, ".repeat(10_000), "<tspan>a</tspan>".repeat(100));
    for name in ["text-decoration", "font-size", "paint-order", "fill", "font-weight", "letter-spacing"] {
        fine(&format!(r#"<g {name}="{long}"><text>{letters}</text></g>"#));
    }
    // a letter with a place of its own has all of it for itself
    let places = "1 ".repeat(50_000);
    let text = format!(r#"<text font-family="{}" x="{places}">{}</text>"#, "a,".repeat(5000), "x".repeat(50_000));
    assert!(bound(&text).contains("inherit"));
    // what files do have
    fine(&format!(
        r#"<g font-family="Arial, Helvetica, sans-serif" stroke="red" stroke-dasharray="5,3,1,3">{}</g>"#,
        shapes(20_000)
    ));
}

// ---- time

#[test]
fn what_every_shape_looks_up_in_those_around_it_is_counted() {
    // each shape asks two dozen times through all of these
    let all = r#"fill="red" stroke="red" x="1" y="1" cx="1" cy="1" r="1" rx="1" ry="1" x1="1" y1="1" x2="1" y2="1" dx="1" dy="1" d="M0 0" k1="1" k2="1" k3="1" k4="1" in="a" in2="b" bias="1" seed="1" mode="a" type="a""#;
    let deep = format!("{}{}{}", format!("<g {all}>").repeat(190), "<path d='M0 0h1'/>".repeat(240_000), "</g>".repeat(190));
    assert!(bound(&deep).contains("inherit"));
}

#[test]
fn comments_and_foreign_elements_count_where_a_reference_walks_over_them() {
    for filler in ["<!---->", "<?a?>", "<x xmlns='y'/>"] {
        let text = format!(r##"<g id="a">{}</g>{}"##, filler.repeat(100_000), r##"<use href="#a"/>"##.repeat(100_000));
        assert!(bound(&text).contains("references grow"), "{filler}");
    }
    // and where a style sheet asks for the neighbour before
    let text = format!("<style>{}</style><a/>{}<a/>", "a:first-child+a{fill:red}".repeat(20_000), "<!---->".repeat(300_000));
    assert!(bound(&text).contains("style sheet"));
}

#[test]
fn a_clip_path_that_many_share_is_walked_for_each_of_them() {
    // `usvg` makes each one once, and then walks over all of them for each use:
    // two to the power of the levels
    let mut inner = r#"<clipPath id="c0"><rect width="9" height="9"/></clipPath>"#.to_string();
    for n in 1..60 {
        let half = format!(r##"<rect width="9" height="9" clip-path="url(#c{})"/>"##, n - 1);
        inner += &format!(r#"<clipPath id="c{n}">{half}{half}</clipPath>"#);
    }
    inner += r##"<rect width="9" height="9" clip-path="url(#c59)"/>"##;
    assert!(bound(&inner).contains("references grow"));
    // one that ten thousand shapes share
    fine(&format!(
        r#"<clipPath id="c"><rect width="9" height="9"/></clipPath>{}"#,
        r##"<rect width="1" height="1" clip-path="url(#c)"/>"##.repeat(10_000)
    ));
}

#[test]
fn each_new_gradient_is_compared_with_all_before_it() {
    let text = format!(
        r##"<linearGradient id="g"><stop/><stop offset="1" stop-color="red"/></linearGradient>{}"##,
        r##"<rect width="1" height="1" fill="url(#g)"/>"##.repeat(150_000)
    );
    assert!(bound(&text).contains("too many copies"));
    // in the units of the picture it is one and the same
    fine(&format!(
        r##"<linearGradient id="g" gradientUnits="userSpaceOnUse" x2="9"><stop/><stop offset="1" stop-color="red"/></linearGradient>{}"##,
        r##"<rect width="1" height="1" fill="url(#g)"/>"##.repeat(150_000)
    ));
}

#[test]
fn a_filter_has_a_bound_for_its_steps() {
    let merge = format!(
        r##"<filter id="f">{}<feMerge>{}</feMerge></filter><rect width="9" height="9" filter="url(#f)"/>"##,
        r#"<feFlood result="a"/>"#.repeat(100_000),
        r#"<feMergeNode in="b"/>"#.repeat(100_000)
    );
    assert!(bound(&merge).contains("filter"));
    let many = format!(
        r##"<filter id="f">{}</filter><rect width="9" height="9" filter="{}"/>"##,
        "<feFlood/>".repeat(2000),
        "url(#f) ".repeat(900)
    );
    assert!(bound(&many).contains("references grow"));
}

#[test]
fn the_text_of_a_file_is_scanned_once() {
    let entities = format!("<svg {}", "<!ENTITY ".repeat(900_000));
    assert!(refused(&entities).starts_with("SVG is past a bound: "));
    let entities = format!("<svg {}", "<!ENTITY a>".repeat(700_000));
    assert!(own(&entities).is_err());
    let spaces = format!("<svg {}", "xmlns".repeat(1_600_000));
    assert!(refused(&spaces).contains("name spaces"));
    // the parser looks for the prefix of a name among all that are declared
    let declared: String = (0..5000).map(|n| format!(" xmlns:a{n}='b'")).collect();
    let prefixes = format!("<svg xmlns='http://www.w3.org/2000/svg'{declared}>{}</svg>", "<a4999:b/>".repeat(500_000));
    assert!(refused(&prefixes).contains("name spaces"));
}

#[test]
fn many_elements_with_one_name_cost_no_more_than_themselves() {
    let same = r#"<g id="a"/>"#.repeat(100_000);
    let urls = "url(#a) ".repeat(500);
    // refused for what it grows to or not, but by counting and at once
    let _ = own(&svg(NINE, &format!(r#"{same}<g filter="{urls}"/>"#)));
    let _ = own(&svg(NINE, &format!(r##"{}{}"##, same, r##"<use href="#a"/>"##.repeat(100_000))));
    let _ = own(&svg(NINE, &format!(r##"{}<text>{}</text>"##, same, r##"<tref href="#a"/>"##.repeat(5_000))));
    let open = "url(#a".repeat(1_000_000);
    assert!(bound(&format!(r#"<g filter="{open}"/>"#)).contains("name"));
    assert!(bound(&format!(r#"<g filter="{}"/>"#, "url(#a)".repeat(1001))).contains("references"));
    let name = "a".repeat(3_000_000);
    assert!(bound(&format!(r#"<g filter="url(#{name})"/>"#)).contains("name"));
    // icons put together from many files have the same names all over
    let icon = r##"<g id="Layer_1"><clipPath id="c"><rect width="9" height="9"/></clipPath><rect id="r" width="1" height="1" clip-path="url(#c)"/><use href="#r"/></g>"##;
    fine(&icon.repeat(500));
}

#[test]
fn a_style_sheet_is_not_read_again_from_the_start_for_each_of_its_parts() {
    // the parser of style sheets works out the line of everything it does not take
    let rules = "a{b:c}".repeat(1_200_000);
    assert!(bound(&format!("<style>{rules}</style>")).contains("style sheet"));
    let style = "a:b;".repeat(1_500_000);
    assert!(bound(&format!(r#"<g style="{style}"/>"#)).contains("style"));
    // and puts all rules in order again after each `<style>`
    let sheets = format!("<style>{}</style>{}", "a a a a{b:c}".repeat(20_000), "<style/>".repeat(200_000));
    assert!(bound(&sheets).contains("style sheet"));
    // an attribute is looked for among all of its element
    let attributes: String = (0..20_000).map(|n| format!(" a{n}=''")).collect();
    let text = format!("<style>{}</style><g{attributes}/>", "[z]{b:c}".repeat(20_000));
    assert!(bound(&text).contains("style sheet"));
}

// ---- what the filler of the renderer must not see

/// A path that ends the process where it is filled: see `cost::MAX_REACH`.
const FAR: &str = r#"<path d="M1000 0L1004 2 1e9 4z"/>"#;

#[test]
fn a_filter_that_draws_another_element_is_refused() {
    // the renderer moves what it draws by the corner of the filter's box
    let moved = |inner: &str| format!(
        r##"<g id="g">{inner}</g><filter id="f"><feImage x="-1000" width="2000" href="#g"/></filter><rect width="9" height="9" filter="url(#f)"/>"##
    );
    for inner in [&format!(r#"<g opacity=".5">{FAR}</g>"#), r#"<rect width="1" height="1"/>"#] {
        assert!(refused(&svg(NINE, &moved(inner))).contains("draws another element"), "{inner}");
    }
    // one that nothing uses is not in the way
    let d = ten(r##"<g id="g"/><filter id="f"><feImage href="#g"/></filter><rect width="10" height="10" fill="red"/>"##);
    assert_eq!(d.at(5, 5), RED);
}

/// A filter with this inside, over a box of this size.
fn filtered(steps: &str, width: u32, height: u32) -> String {
    format!(
        r##"<filter id="f" x="0" y="0" width="1" height="1">{steps}</filter><rect width="{width}" height="{height}" filter="url(#f)"/>"##
    )
}

#[test]
fn a_matrix_of_a_filter_is_counted_with_its_rows() {
    // as many rows as the file says are kept, each as long as the picture
    let matrix = |x: usize, y: usize| format!(r#"<feConvolveMatrix order="{x} {y}" kernelMatrix="{}"/>"#, "1 ".repeat(x * y));
    for (x, y) in [(1, 2_000_000), (2_000_000, 1), (1, 257), (257, 1)] {
        assert_eq!(bound(&filtered(&matrix(x, y), 700, 1)), "SVG is past a bound: a matrix in a filter is too large");
    }
    // a number without the matrix for it
    let alone = r#"<feConvolveMatrix order="1 4000000" kernelMatrix="1"/>"#;
    assert_eq!(bound(&filtered(alone, 700, 1)), "SVG is past a bound: a matrix in a filter is too large");
    fine(&filtered(&matrix(3, 3), 9, 9));
    fine(&filtered(&matrix(256, 1), 9, 1));
    // within the bound they are held beside the pictures of the filter
    let (clock, asked) = (Clock(None), AtomicBool::new(false));
    let fonts = fonts::Fonts::new(&clock);
    let resolvers = Resolvers { image_href: closed(&asked), font: &fonts };
    let tree = Tree::from_str(&svg(NINE, &filtered(&matrix(1, 256), 9, 9)), &Options::default(), &resolvers).unwrap();
    let at = |scale: f32| crate::cost::check(tree.root(), Transform::from_scale(scale, 1.0), 100_000, 9, &clock);
    at(4000.0).unwrap();
    assert_eq!(at(21_500.0), Err("SVG is past a bound: it takes too much memory to draw".into()));
}

/// The answer of the count alone, without a drawing.
fn counted(size: &str, inner: &str) -> Result<(), String> {
    let (clock, asked) = (Clock(None), AtomicBool::new(false));
    let fonts = fonts::Fonts::new(&clock);
    let resolvers = Resolvers { image_href: closed(&asked), font: &fonts };
    let tree = Tree::from_str(&svg(size, inner), &Options::default(), &resolvers).unwrap();
    crate::cost::check(tree.root(), Transform::identity(), tree.size().width() as u32, tree.size().height() as u32, &clock)
}

#[test]
fn the_count_has_lists_for_the_rows_an_outline_is_on() {
    use crate::cost::rows_of;
    let small = resvg::tiny_skia::Rect::from_ltrb(0.0, 1000.0, 5.0, 1010.0).unwrap();
    assert_eq!(rows_of(small, Transform::identity(), 2e8, 0.0), (999, 1011));
    assert_eq!(rows_of(small, Transform::identity(), 2e8, 20.0), (979, 1031));
    assert_eq!(rows_of(small, Transform::from_scale(1.0, 2.0), 2e8, 0.0), (1999, 2021));
    assert_eq!(rows_of(small, Transform::identity(), 1005.0, 0.0), (999, 1005));
    assert_eq!(rows_of(small, Transform::from_translate(0.0, -5000.0), 700.0, 0.0), (0, 0));
    assert_eq!(rows_of(small, Transform::from_translate(0.0, 5000.0), 700.0, 0.0), (700, 700));
    assert_eq!(rows_of(small, Transform::from_translate(0.0, f32::NAN), 700.0, 0.0), (0, 700));
    // a tile that is one pixel wide, as high as memory allows, with small paths
    let tile = format!(
        r##"<pattern id="p" patternUnits="userSpaceOnUse" width="1" height="200000000">{}</pattern><rect width="9" height="9" fill="url(#p)"/>"##,
        r#"<path d="M0 0h1v1z"/>"#.repeat(2000)
    );
    counted(NINE, &tile).unwrap();
}

#[test]
fn lines_without_an_outline_are_counted_by_the_pixels_along_them() {
    let size = r#"width="700" height="700""#;
    let line = |paint: &str, d: &str, count: usize| {
        let more = r#"<linearGradient id="g"><stop stop-color="red"/><stop offset="1"/></linearGradient>"#;
        counted(size, &format!(r#"{more}<path fill="none" stroke="{paint}" d="M0 350{}"/>"#, d.repeat(count)))
    };
    let slow = Err("SVG is past a bound: it takes too long to draw".to_string());
    for (d, start) in [("l699 1-699 1 699-1-699-1", ""), ("l1 699 1-699-1 699-1-699", "M350 0")] {
        let line = |paint: &str, count: usize| line(paint, &format!("{start}{}", d.repeat(100)), count);
        assert_eq!(line("red", 150), slow, "{d}");
        line("red", 20).unwrap();
        assert_eq!(line("url(#g)", 40), slow, "{d}");
        line("url(#g)", 5).unwrap();
    }
    // level ones are filled in one go
    line("red", "h699h-699", 30_000).unwrap();
    // most of a long line is outside of the picture
    line("red", "l90000 1-90000 1", 1000).unwrap();
}

#[test]
fn the_outline_for_the_box_of_a_stroke_is_counted_before_it_is_made() {
    let large = Err("SVG is past a bound: it takes too much memory to draw".to_string());
    let line = |width: f32, count: usize| {
        format!(r#"<path fill="none" stroke="red" stroke-width="{width}" stroke-linejoin="round" d="M1 1h1{}"/>"#, "-1 1".repeat(count / 2))
    };
    let layer = |inner: &str| format!(r#"<g opacity=".5"><g>{inner}</g></g>"#);
    // without a layer nobody asks for the box
    counted(NINE, &line(1.0, 2_200_000)).unwrap();
    assert_eq!(counted(NINE, &layer(&line(1.0, 2_200_000))), large);
    counted(NINE, &layer(&line(1.0, 200_000))).unwrap();
    // also after a layer that is outside of the picture
    let outside = r#"<g opacity=".5"><path stroke="red" d="M900 900h9"/></g>"#;
    assert_eq!(counted(NINE, &format!("{outside}{}", layer(&line(1.0, 2_200_000)))), large);
    // a wide stroke has more curves in each corner
    assert_eq!(counted(NINE, &layer(&line(4000.0, 400_000))), large);
    // so has a layer in a tile or in a mask that is drawn for a layer
    let inner = layer(&line(1.0, 2_200_000));
    let tile = format!(r#"<pattern id="p" patternUnits="userSpaceOnUse" width="9" height="9">{inner}</pattern>"#);
    assert_eq!(counted(NINE, &format!(r##"{tile}{}"##, layer(r##"<rect width="9" height="9" fill="url(#p)"/>"##))), large);
    let mask = format!(r#"<mask id="m">{inner}</mask>"#);
    assert_eq!(counted(NINE, &format!(r##"{mask}{}"##, layer(r##"<rect width="9" height="9" mask="url(#m)"/>"##))), large);
    // a miter limit past every corner makes it the outline that says how far it goes
    let far = |count: usize| {
        let d = "q1 2 2 0-1-2-2 0".repeat(count / 2);
        counted(NINE, &format!(r#"<path fill="none" stroke="red" stroke-miterlimit="9999999" d="M1 1{d}"/>"#))
    };
    assert_eq!(far(640_000), large);
    far(200_000).unwrap();
}

#[test]
fn the_outline_of_a_stroke_has_no_more_points_than_are_counted() {
    use resvg::tiny_skia::{LineCap, LineJoin, Stroke};
    let mut seed = 7u32;
    let mut next = move || {
        seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12345);
        (seed >> 16) as f32 / 65535.0
    };
    let mut lines = Vec::new();
    // corners of one size, from a line that goes on to one that goes back
    for turn in [0.0f32, 0.001, 0.03, 0.1, 0.3, 0.6, 1.0, 1.4, 1.5, 1.57, 1.571, 1.58, 2.0, 2.6, 3.1, 3.1415, 3.1416] {
        for (far, step) in [(0.0, 5.0), (90_000.0, 0.7), (900_000_000.0, 3000.0)] {
            let (mut d, mut way) = (format!("M{far} {far}l"), 0.0f32);
            for n in 0..60 {
                d += &format!("{} {} ", step * way.cos(), step * way.sin());
                way += if n % 3 == 0 { -turn } else { turn };
            }
            lines.push(d);
        }
    }
    // steps too short to be one, figures that are closed, points alone, curves
    // that go back in one line and others
    for size in [30.0f32, 0.0003, 0.00005] {
        for piece in ["l", "z", "zM9 9", "q", "c", "h0v0", "zl", "smooth", "straight", "nearly", "hook", "loop"] {
            let mut d = String::from("M5 5");
            for n in 0..40 {
                let (x, y) = ((next() - 0.5) * size, (next() - 0.5) * size);
                d += &match piece {
                    "q" => format!("q{} {} {x} {y}", 3.0 * x, 3.0 * y),
                    "c" => format!("c{} {} {} {} {x} {y}", 9.0 * x, 9.0 * y, -8.0 * x, -8.0 * y),
                    // most curves of a drawing, and some that are a line or nearly one
                    "smooth" => format!("c{} {} {} {} {x} {y}", 0.3 * x, 0.2 * y, 0.6 * x, 0.8 * y),
                    "straight" => format!("c{} {} {} {} {x} {y}l{y} {x}", 0.3 * x, 0.3 * y, 0.7 * x, 0.7 * y),
                    "nearly" => format!("c0 0 {} {} {x} {y}q{} {} {x} {y}", 0.7 * x + 0.003 * size, 0.7 * y, 0.5 * x, 0.501 * y),
                    "hook" => format!("c{} {} {x} {y} {x} {y}h{}", 0.003 * y, -0.003 * x, 0.0001 * size),
                    "loop" => format!("c{} {} {} {} {x} {y}", 2.0 * x - y, 2.0 * y + x, -x - y, x - y),
                    _ if n % 4 == 3 => format!("{piece}l{x} {y}").replace("ll", "l"),
                    _ => format!("l{x} {y}"),
                };
            }
            lines.push(d.replace("zl", "z").replace('z', "zm1 1l1 1").replace("1 1M9 9", "1 1M9 9h0"));
        }
    }
    lines.push("M1 1h0M2 2zM3 3h0z".repeat(9));
    // some of all that, in any order
    for _ in 0..200 {
        let mut d = String::from("M5 5");
        for _ in 0..30 {
            let size = [20.0, 20.0, 0.01, 0.0001][(next() * 3.99) as usize];
            let mut some = |of: f32| (next() - 0.5) * size * of;
            let (x, y, u, v, a, b) = (some(1.0), some(1.0), some(1.0), some(1.0), some(0.01), some(0.01));
            d += &match (next() * 10.99) as usize {
                0 => format!("c{u} {v} {v} {a} {x} {y}"),
                1 => format!("c{} {} {} {} {x} {y}", 0.3 * x + a, 0.3 * y + b, 0.7 * x + b, 0.7 * y + a),
                2 => format!("c{a} {b} {x} {y} {x} {y}"),
                3 => format!("c0 0 {x} {y} {x} {y}"),
                4 => format!("q{} {} {x} {y}", 0.5 * x + a, 0.5 * y + b),
                5 => format!("q{u} {v} {x} {y}"),
                6 => format!("c0 0 0 0 0 0l{x} {y}"),
                7 => format!("zm{x} {y}"),
                8 => format!("c{} {} {} {} {x} {y}", 0.7 * x, 0.7 * y, x + a, y + b),
                _ => format!("l{x} {y}"),
            };
        }
        lines.push(d);
    }
    let mut close = 0;
    for d in &lines {
        for width in [0.5f32, 20.0, 100.0, 600.0, 4000.0] {
            for (cap, end) in [("butt", LineCap::Butt), ("round", LineCap::Round), ("square", LineCap::Square)] {
                for (join, corner) in [("miter", LineJoin::Miter), ("round", LineJoin::Round), ("bevel", LineJoin::Bevel)] {
                    let how = format!(r#"stroke-width="{width}" stroke-linecap="{cap}" stroke-linejoin="{join}""#);
                    let text = svg(NINE, &format!(r#"<path fill="none" stroke="red" {how} d="{d}"/>"#));
                    let tree = Tree::from_str(&text, &Options::default(), &Resolvers::default()).unwrap();
                    let Some(resvg::usvg::Node::Path(path)) = tree.root().children().first() else { continue };
                    let stroke = Stroke { width, line_cap: end, line_join: corner, ..Stroke::default() };
                    let Some(made) = path.data().stroke(&stroke, 1.0) else { continue };
                    let made = made.points().len();
                    if join == "round" {
                        // The corners alone, beside those that are cut, which
                        // have one point more without the curves.
                        let points = |curves: f64| if curves > 0.0 { 2.0 * curves - 1.0 } else { 0.0 };
                        let bevel = path.data().stroke(&Stroke { line_join: LineJoin::Bevel, ..stroke }, 1.0).unwrap().points().len();
                        let counted = cost::corners(path.data(), path.stroke().unwrap(), Some(1.0), points);
                        assert!(made as f64 - bevel as f64 <= counted, "{made} - {bevel} > {counted}: {how} {d}");
                    }
                    let (line, more) = cost::outlined(path.data(), path.stroke().unwrap());
                    let counted = (line + 2.0) * cost::SIDES + more;
                    assert!(made as f64 <= counted, "{made} > {counted}: {how} {d}");
                    close += usize::from(made as f64 * 2.0 > counted);
                }
            }
        }
    }
    // and not far more either
    assert!(close > 500, "{close}");
}

#[test]
fn a_long_line_that_turns_a_little_at_each_point_is_drawn_with_any_width() {
    // the coast of a map: 300,000 points in metres, no corner sharper than 6 degrees
    let line = |count: usize, turn: f32| {
        let (mut d, mut way) = (String::from("M50000 50000l"), 0.0f32);
        for n in 0..count {
            d += &format!("{:.1} {:.1} ", 30.0 * way.cos(), 30.0 * way.sin());
            way += if n % 400 < 200 { turn } else { -turn };
        }
        d
    };
    let map = r#"width="1000" height="1000" viewBox="0 0 100000 100000""#;
    let coast = line(300_000, 0.1);
    // the same with a curve from each point to the next
    let bent = |count: usize| {
        let (mut d, mut way) = (String::from("M50000 50000c"), 0.0f32);
        for n in 0..count {
            let (x, y, turn) = (30.0 * way.cos(), 30.0 * way.sin(), if n % 400 < 200 { 0.1 } else { -0.1 });
            way += turn;
            let (u, v) = (x + 30.0 * way.cos(), y + 30.0 * way.sin());
            d += &format!("{:.2} {:.2} {:.2} {:.2} {u:.2} {v:.2} ", 0.7 * x, 0.7 * y, u - 0.7 * (u - x), v - 0.7 * (v - y));
        }
        d
    };
    let curves = bent(80_000);
    for width in [600, 3000] {
        counted(map, &format!(r#"<path fill="none" stroke="red" stroke-width="{width}" stroke-linejoin="round" d="{curves}"/>"#)).unwrap();
    }
    for width in [30, 150, 600, 3000] {
        for ends in ["", r#" stroke-linecap="round""#] {
            counted(map, &format!(r#"<path fill="none" stroke="red" stroke-width="{width}" stroke-linejoin="round"{ends} d="{coast}"/>"#)).unwrap();
        }
    }
    // the same number of sharp ones is still too much
    let sharp = line(300_000, 2.5);
    let text = format!(r#"<path fill="none" stroke="red" stroke-width="600" stroke-linejoin="round" d="{sharp}"/>"#);
    assert!(counted(map, &text).is_err());
    // and so are curves that go back in their own line, with any corners
    let back = |count: usize| format!(r#"<path fill="none" stroke="red" stroke-width="4000" d="M1-9000{}"/>"#, "q30 0 10 0-30 0-10 0".repeat(count / 2));
    assert!(counted(NINE, &back(300_000)).is_err());
    counted(NINE, &back(20_000)).unwrap();
    // others are not taken for such
    let plain = format!(r#"<path fill="none" stroke="red" stroke-width="4000" d="M1-9000{}"/>"#, "c3 0 7 0 10 0-3 3-7 3-10 0".repeat(100_000));
    counted(NINE, &plain).unwrap();
}

#[test]
fn a_long_text_with_a_stroke_is_refused_before_its_outline_is_made() {
    let much = Err("SVG is past a bound: too much text".to_string());
    let letters = |count: u64| "#".repeat(count as usize);
    let (most, more) = (letters(MAX_OUTLINED), letters(MAX_OUTLINED + 1));
    let sheet = "<style>.a{stroke:red}.b{stroke:none}.c{stroke:inherit}</style>";
    // {} is the text: a stroke of its own, one of a group, of a style, of a
    // style sheet, of a part, and one that a copy gets from where it stands
    for (stroke, with) in [
        (true, r#"<text stroke="red">{}</text>"#),
        (true, r#"<g stroke="red"><g><text>{}</text></g></g>"#),
        (true, r#"<g stroke="red"><text stroke="inherit">{}</text></g>"#),
        (true, r#"<text style="fill:none;stroke:#123">{}</text>"#),
        // both the one from around and none are said, in any order
        (true, r#"<g stroke="red"><text stroke="none" style="stroke:inherit">{}</text></g>"#),
        (true, r#"<g stroke="red"><text style="stroke:inherit" stroke="none">{}</text></g>"#),
        (true, r#"<g stroke="red"><text stroke="none" class="c">{}</text></g>"#),
        (true, r#"<g stroke="red"><text stroke="inherit" class="b">{}</text></g>"#),
        (true, r#"<g stroke="red"><text class="b c">{}</text></g>"#),
        (true, r#"<g stroke="red"><text style="stroke:inherit;stroke:none">{}</text></g>"#),
        (true, r#"<g stroke="red"><g stroke="none" class="c"><text>{}</text></g></g>"#),
        (true, r##"<defs><text id="t" stroke="none" style="stroke:inherit">{}</text></defs><use href="#t" stroke="red"/>"##),
        (true, r##"<defs><text id="t" stroke="inherit" class="b">{}</text></defs><use href="#t" stroke="red"/>"##),
        (true, r#"<g class="a"><text>{}</text></g>"#),
        (true, r#"<text class="a">{}</text>"#),
        (true, r#"<text>{}<tspan stroke="red">b</tspan></text>"#),
        (true, r#"<text><tspan><tspan class="a">{}</tspan></tspan></text>"#),
        (true, r##"<defs><text id="t">{}</text></defs><use href="#t" stroke="red"/>"##),
        (true, r##"<defs><g id="t"><text>{}</text></g><use id="u" href="#t"/></defs><g class="a"><use href="#u"/></g>"##),
        (true, r##"<defs><g stroke="none"><text id="t">{}</text></g></defs><use href="#t" stroke="red"/>"##),
        (false, r#"<text>{}</text>"#),
        (false, r#"<path stroke="red" d="M0 0h9"/><text>{}</text>"#),
        (false, r#"<g stroke="red"><text stroke="none">{}</text></g>"#),
        (false, r#"<g class="a"><text class="b">{}</text></g>"#),
        (false, r#"<g stroke="none"><text class="c">{}</text></g>"#),
        (false, r#"<g class="a"><g style="stroke: none "><text><tspan>{}</tspan></text></g></g>"#),
        (false, r##"<defs><g stroke="none" id="t"><text>{}</text></g></defs><use href="#t" stroke="red"/>"##),
        (false, r##"<defs><text id="t">{}</text></defs><use href="#t"/><use href="#t" stroke="none"/>"##),
    ] {
        let file = |letters: &str| svg(NINE, &format!("{sheet}{}", with.replace("{}", letters)));
        assert_eq!(check_only(&file(&more)), if stroke { much.clone() } else { Ok(()) }, "{with}");
        check_only(&file(&letters(MAX_OUTLINED - 1))).unwrap();
    }
    check_only(&svg(NINE, &format!(r#"<text stroke="red">{most}</text>"#))).unwrap();
    // the names on a map, each with a stroke: as many letters as without
    let names = r##"<text x="5" y="5" stroke="#fff" stroke-width="3" stroke-linejoin="round" paint-order="stroke">Some long name</text>"##;
    check_only(&svg(NINE, &names.repeat(7000))).unwrap();
    check_only(&svg(NINE, &format!(r#"<g stroke="red">{}</g>"#, names.repeat(7000)))).unwrap();
}

#[test]
fn curves_that_are_large_for_their_stroke_are_counted_as_the_many_they_become() {
    let mut seed = 1u32;
    let mut curves = |far: f32, size: f32, count: usize, width: f32| {
        let mut next = || {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12345);
            ((seed >> 16) as f32 / 65535.0 - 0.5) * 2.0 * size
        };
        let mut d = format!("M{far} {far}");
        for _ in 0..count {
            d += &format!("Q{} {} {} {}", far + next(), far + next(), far + next(), far + next());
        }
        counted(NINE, &format!(r#"<path fill="none" stroke="red" stroke-width="{width}" d="{d}"/>"#))
    };
    for width in [1.2, 3.0] {
        assert!(curves(0.0, 190_000.0, 6000, width).is_err());
        curves(0.0, 190_000.0, 100, width).unwrap();
        // small ones may be as many, near and far out
        curves(0.0, 300.0, 6000, width).unwrap();
        curves(150_000.0, 300.0, 6000, width).unwrap();
    }
}

#[test]
fn strokes_that_lie_over_themselves_are_counted_by_what_is_on_a_row() {
    // short lines, each narrow, all on the same few rows of a high picture
    let mut line = String::from("M0 0");
    for n in 0..100_000 {
        line += &format!("L{} {}", n % 7, n * 3 % 5);
    }
    let high = r#"width="700" height="700""#;
    let stroke = |more: &str, d: &str| svg(high, &format!(r#"<path fill="none" stroke="red" {more} d="{d}"/>"#));
    let slow = "SVG is past a bound: it takes too long to draw";
    assert_eq!(refused(&stroke(r#"stroke-width="5""#, &line)), slow);
    own(&stroke("", &line)).unwrap();
    // dashes, of which the file says only how short they are
    let dashes = |width: u32, dash: f64, cap: &str| {
        stroke(&format!(r#"stroke-width="{width}" stroke-dasharray="{dash}" stroke-linecap="{cap}""#), "M0 0L300 700L600 0")
    };
    assert_eq!(refused(&dashes(30, 0.001, "butt")), slow);
    assert_eq!(refused(&dashes(3, 0.001, "round")), slow);
    // a longer line has room for as many: then it is the memory of their edges
    let mut long = String::from("M0 0");
    for n in 0..350 {
        long += &format!("H{}V{}", if n % 2 == 0 { 700 } else { 0 }, n * 2);
    }
    let answer = refused(&stroke(r#"stroke-width="2" stroke-dasharray="0.3" stroke-linecap="round""#, &long));
    assert_eq!(answer, "SVG is past a bound: it takes too much memory to draw");
    own(&stroke(r#"stroke-width="2" stroke-dasharray="4 2" stroke-linecap="round""#, &long)).unwrap();
    // what a drawing holds: a long curve with many points, and a map of dashes
    let mut plot = String::from("M0 350");
    for n in 0..20_000 {
        plot += &format!("L{} {}", n as f32 * 0.035, 350 + n * 7919 % 41 - 20);
    }
    own(&stroke(r#"stroke-width="3" stroke-linejoin="round""#, &plot)).unwrap();
}

#[test]
fn a_layer_is_left_out_only_where_the_renderer_leaves_it_out() {
    // At places this far out a number is off by a hundred pixels, and the
    // renderer's own box of the layer may touch the picture where the exact one
    // does not. Whatever this answers, it must answer.
    for edge in 0..200 {
        let inner = format!(
            r#"<g opacity=".5"><path d="M-1e9 0L{e} 4 {e} 0z"/><path d="M{e} 0L{e} 2 -1e9 4z"/></g>"#,
            e = -200.0 + edge as f64 * 1.013
        );
        let _ = own(&svg(NINE, &inner));
        let _ = own(&svg(NINE, &format!(r#"<g transform="rotate(30)">{inner}</g>"#)));
    }
}

#[test]
fn boxes_the_renderer_fills_are_held_to_the_same_reach() {
    let turned = |inner: &str| format!(r#"<g transform="rotate(7) skewX(20)">{inner}</g>"#);
    let shape = r##"<rect width="9" height="9" mask="url(#m)" clip-path="url(#c)"/>"##;
    let mask = |place: &str| format!(r#"<mask id="m" maskUnits="userSpaceOnUse" {place}><rect width="9" height="9" fill="red"/></mask>"#);
    for place in [r#"x="-5e8" width="1e9" y="0" height="4""#, r#"x="-5e8" width="1e9" y="-5e8" height="1e9""#] {
        let answer = bound(&turned(&format!("{}{shape}", mask(place))));
        assert!(answer.contains("too far out"), "{place}: {answer}");
    }
    // a mask in a mask
    let two = r##"<mask id="n" maskUnits="userSpaceOnUse" x="-5e8" width="1e9" y="0" height="4"><rect width="9" height="9"/></mask>
        <mask id="m" mask="url(#n)"><rect width="9" height="9" fill="red"/></mask>"##;
    assert!(bound(&turned(&format!("{two}{shape}"))).contains("too far out"));
    // the box of a clip path, of a view inside the picture, of a symbol, of a marker
    let clip = r#"<clipPath id="c"><rect x="-5e8" width="1e9" height="4"/></clipPath>"#;
    assert!(bound(&turned(&format!("{clip}{shape}"))).contains("too far out"));
    let view = r#"<svg x="-4e6" width="8e6" height="4"><rect x="4e6" width="9" height="9"/></svg>"#;
    assert!(bound(&turned(view)).contains("too far out"));
    let symbol = r##"<symbol id="s"><rect x="4e6" width="9" height="9"/></symbol><use href="#s" x="-4e6" width="8e6" height="4"/>"##;
    assert!(bound(&turned(symbol)).contains("too far out"));
    let marker = r##"<marker id="k" markerUnits="userSpaceOnUse" markerWidth="1e9" markerHeight="4"><rect width="9" height="9"/></marker><path d="M0 0L5 5" marker-end="url(#k)"/>"##;
    assert!(bound(&turned(marker)).contains("too far out"));
    // a line under text
    let under = r#"<text font-size="1e8" textLength="1e9" text-decoration="underline" transform="scale(.1)">a</text>"#;
    let _ = own(&svg(NINE, &turned(under)));
    // the largest box a filter has is five times the picture, turned
    let filter = r##"<filter id="f" filterUnits="userSpaceOnUse" x="-5e8" y="-5e8" width="1e9" height="1e9"><feOffset/></filter>"##;
    let text = svg(r#"width="32000" height="400""#, &format!(r##"{filter}<g transform="rotate(45)"><rect width="9" height="9" filter="url(#f)"/></g>"##));
    let _ = own(&text);
    // a stroke that reaches far by its points, and one that cannot be worked out
    for stroke in [r#"stroke-width="1e6""#, r#"stroke-width="1000" stroke-miterlimit="1e9""#, r#"stroke-width="1e9" stroke-linecap="square""#] {
        let _ = own(&svg(NINE, &turned(&format!(r#"<path d="M0 0L9 0L0 .000001" stroke="red" {stroke}/>"#))));
    }
}

/// Files that ended the process or came close to it, at sizes and turns around.
#[test]
fn turns_of_what_is_far_out_have_an_answer() {
    for angle in [0, 1, 30, 45, 89] {
        for far in ["1e5", "3e5", "1e6", "1e7", "1e8", "9e8"] {
            for inner in [
                format!(r#"<path d="M0 0L4 2 {far} 4z"/>"#),
                format!(r#"<path d="M-{far} 0L4 2 {far} 4z" stroke="red" stroke-width="3"/>"#),
                format!(r#"<mask id="m" maskUnits="userSpaceOnUse" x="-{far}" width="{far}" y="0" height="5"><rect width="9" height="9"/></mask><rect width="9" height="9" mask="url(#m)"/>"#),
                format!(r##"<clipPath id="c"><path d="M0 0L4 2 {far} 4z"/></clipPath><rect width="9" height="9" clip-path="url(#c)"/>"##),
                format!(r#"<g opacity=".5"><path d="M0 0L4 2 {far} 4z"/></g>"#),
            ] {
                let _ = own(&svg(NINE, &format!(r#"<g transform="rotate({angle})">{inner}</g>"#)));
            }
        }
    }
}

#[test]
fn a_tile_of_a_pattern_is_counted_before_its_size_is_one_that_can_be() {
    for size in [r#"width="5" height="1e9""#, r#"width="1e9" height="5""#, r#"width="1e9" height="1e9""#] {
        let tile = format!(
            r##"<pattern id="p" {size} patternUnits="userSpaceOnUse"><circle r="3"/></pattern><rect width="9" height="9" fill="url(#p)"/>"##
        );
        let text = svg(r#"viewBox="0 0 9 9""#, &tile);
        for side in [9, 300, 4000] {
            let answer = work(text.as_bytes(), Wanted::Fit(side, side), &Clock(None));
            assert!(answer.unwrap_err().contains("too much memory"), "{size} {side}");
        }
    }
}

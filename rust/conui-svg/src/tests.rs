use super::*;

fn svg(size: &str, inner: &str) -> String {
    format!(r#"<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" {size}>{inner}</svg>"#)
}

/// Drawn without a deadline, so that what is refused is refused by counting.
fn own(text: &str) -> Result<Drawn, String> {
    on_a_stack_of(STACK, text)
}

fn on_a_stack_of(size: usize, text: &str) -> Result<Drawn, String> {
    quiet();
    std::thread::scope(|scope| {
        let thread = std::thread::Builder::new().name(THREAD.into()).stack_size(size);
        let thread = thread.spawn_scoped(scope, || work(text.as_bytes(), Wanted::Own, &Clock(None)));
        thread.unwrap().join().unwrap_or_else(|_| Err(PANIC.into()))
    })
}

fn ten(inner: &str) -> Drawn {
    own(&svg(r#"width="10" height="10""#, inner)).unwrap()
}

#[track_caller]
fn refused(text: &str) -> String {
    own(text).unwrap_err()
}

impl Drawn {
    fn at(&self, x: u32, y: u32) -> [u8; 4] {
        let i = ((y * self.width + x) * 4) as usize;
        self.pixels[i..i + 4].try_into().unwrap()
    }
}

const RED: [u8; 4] = [255, 0, 0, 255];
const BLUE: [u8; 4] = [0, 0, 255, 255];
const NONE: [u8; 4] = [0, 0, 0, 0];

// ---- what is drawn

#[test]
fn shapes_and_paths() {
    let d = ten(r#"<rect width="5" height="10" fill="red"/><path d="M5 0h5v5h-5z" fill="blue"/>"#);
    assert_eq!((d.width, d.height, d.own), (10, 10, (10.0, 10.0)));
    assert_eq!((d.at(1, 1), d.at(7, 1), d.at(7, 7)), (RED, BLUE, NONE));
    let d = ten(r#"<circle cx="5" cy="5" r="4" fill="red"/>"#);
    assert_eq!((d.at(5, 5), d.at(0, 0)), (RED, NONE));
}

#[test]
fn half_transparent_pixels_are_not_premultiplied() {
    let d = ten(r#"<rect width="10" height="10" fill="red" fill-opacity="0.5"/>"#);
    let [r, g, b, a] = d.at(5, 5);
    assert_eq!((r, g, b), (255, 0, 0));
    assert!((127..=128).contains(&a));
}

#[test]
fn gradients_transforms_and_references() {
    let d = ten(
        r##"<linearGradient id="g"><stop stop-color="red"/><stop offset="1" stop-color="blue"/></linearGradient>
        <rect width="10" height="10" fill="url(#g)"/>"##,
    );
    assert!(d.at(0, 5)[0] > 200 && d.at(9, 5)[2] > 200);
    let d = ten(
        r##"<defs><rect id="r" width="2" height="2" fill="red"/></defs>
        <use xlink:href="#r" x="4" y="4"/><g transform="translate(8 0) scale(.5)"><use href="#r"/></g>"##,
    );
    assert_eq!((d.at(0, 0), d.at(5, 5), d.at(8, 0), d.at(9, 1)), (NONE, RED, RED, NONE));
}

#[test]
fn style_sheets_clips_masks_filters_and_patterns() {
    let d = ten(
        r##"<style>.a{fill:red}</style><clipPath id="c"><rect width="5" height="10"/></clipPath>
        <rect class="a" width="10" height="10" clip-path="url(#c)"/>"##,
    );
    assert_eq!((d.at(1, 1), d.at(8, 1)), (RED, NONE));
    let d = ten(
        r##"<mask id="m"><rect width="5" height="10" fill="white"/></mask>
        <rect width="10" height="10" fill="red" mask="url(#m)"/>"##,
    );
    assert_eq!((d.at(1, 1), d.at(8, 1)), (RED, NONE));
    let d = ten(
        r##"<filter id="f" x="0" y="0" width="1" height="1"><feFlood flood-color="blue"/></filter>
        <rect width="10" height="10" fill="red" filter="url(#f)"/>"##,
    );
    assert_eq!(d.at(5, 5), BLUE);
    let d = ten(
        r##"<pattern id="p" width="4" height="4" patternUnits="userSpaceOnUse"><rect width="2" height="4" fill="red"/></pattern>
        <rect width="10" height="10" fill="url(#p)"/>"##,
    );
    assert!(d.at(1, 1)[3] > 200 && d.at(3, 1)[3] < 60);
}

#[test]
fn text_is_drawn_with_a_font_of_the_system_or_said_not_to_be() {
    let d = own(&svg(r#"width="60" height="20""#, r#"<text x="2" y="16" font-size="16">Hello</text>"#)).unwrap();
    let inked = d.pixels.chunks(4).filter(|p| p[3] > 0).count();
    assert_eq!(d.without_text, inked == 0);
    if cfg!(windows) {
        assert!(inked > 50, "no text with the fonts of Windows");
    }
    assert!(FONT_READS.load(Ordering::Relaxed) <= 1);
}

#[test]
fn a_system_without_fonts_draws_the_rest_and_says_so() {
    let clock = Clock(None);
    let fonts = fonts::Fonts::of(&clock, vec![]);
    let text = svg(r#"width="10" height="10""#, r#"<rect width="10" height="10" fill="red"/><text y="9">Hello</text>"#);
    let d = work_with(text.as_bytes(), Wanted::Own, &clock, &fonts).unwrap();
    assert!(d.without_text);
    assert!(d.pixels.chunks(4).all(|p| p == RED));
}

#[test]
fn a_picture_without_text_reads_no_font() {
    let clock = Clock(None);
    let fonts = fonts::Fonts::of(&clock, vec!["/no/such/folder".into()]);
    let d = work_with(svg(r#"width="1" height="1""#, "<g/>").as_bytes(), Wanted::Own, &clock, &fonts).unwrap();
    assert!(!d.without_text);
}

#[test]
fn a_font_the_file_brings_or_names_is_not_taken() {
    let d = own(&svg(
        r#"width="60" height="20""#,
        r#"<style>@font-face{font-family:Mine;src:url(mine.ttf)} @import url(mine.css);</style>
        <text x="2" y="16" font-family="Mine" font-size="16">Hello</text>"#,
    ));
    // drawn with another one, or said to be missing
    let d = d.unwrap();
    assert_eq!(d.without_text, d.pixels.iter().all(|b| *b == 0));
}

// ---- the size

#[test]
fn one_picture_at_two_sizes_is_sharp_at_both() {
    let text = svg(r#"width="10" height="20""#, r#"<rect width="5" height="20" fill="red"/>"#);
    let small = draw(text.as_bytes(), Wanted::Fit(10, 100), None).unwrap();
    let large = draw(text.as_bytes(), Wanted::Fit(4000, 1000), None).unwrap();
    assert_eq!((small.width, small.height), (10, 20));
    assert_eq!((large.width, large.height, large.own), (500, 1000, (10.0, 20.0)));
    // no pixel between the two colours: drawn at the size, not scaled to it
    assert!(large.pixels.chunks(4).all(|p| p == RED || p == NONE));
    assert_eq!((large.at(249, 500), large.at(250, 500)), (RED, NONE));
}

#[test]
fn a_part_is_that_part_alone() {
    let text = svg(r#"width="10" height="10""#, r#"<rect x="5" width="5" height="10" fill="red"/>"#);
    let d = draw(text.as_bytes(), Wanted::Part([4.0, 0.0, 2.0, 2.0], 100, 50), None).unwrap();
    assert_eq!((d.width, d.height), (100, 50));
    assert_eq!((d.at(49, 10), d.at(50, 10)), (NONE, RED));
    for part in [[0.0, 0.0, 0.0, 1.0], [f64::NAN, 0.0, 1.0, 1.0], [0.0, 0.0, 1e-300, 1.0]] {
        assert!(draw(text.as_bytes(), Wanted::Part(part, 10, 10), None).is_err());
    }
}

#[test]
fn a_huge_canvas_is_made_smaller_or_refused_never_allocated() {
    let text = svg(r#"width="1e8" height="2e8""#, r#"<rect width="1e8" height="2e8" fill="red"/>"#);
    let d = own(&text).unwrap();
    assert!(d.width as u64 * d.height as u64 <= MAX_PIXELS && d.height > 5000);
    assert_eq!(d.at(5, 5), RED);
    for size in [r#"width="1e30" height="1""#, r#"width="1e-20" height="1e20""#, r#"width="99999999" height="1""#] {
        if let Ok(d) = own(&svg(size, r#"<rect width="9" height="9"/>"#)) {
            assert!(d.width as u64 * d.height as u64 <= MAX_PIXELS);
        }
    }
    let small = svg(r#"width="1" height="1""#, "");
    assert!(draw(small.as_bytes(), Wanted::Part([0.0, 0.0, 1.0, 1.0], 4001, 4000), None).is_err());
    assert!(draw(small.as_bytes(), Wanted::Part([0.0, 0.0, 1.0, 1.0], u32::MAX, u32::MAX), None).is_err());
    let d = draw(small.as_bytes(), Wanted::Fit(u32::MAX, u32::MAX), None).unwrap();
    assert!(d.width as u64 * d.height as u64 <= MAX_PIXELS);
}

// ---- nothing out of the file

#[test]
fn a_file_an_svg_names_is_not_opened() {
    // An SVG that would paint everything red, if anything read it.
    let file = std::env::temp_dir().join(format!("conui-svg-named-{}.svg", std::process::id()));
    std::fs::write(&file, svg(r#"width="10" height="10""#, r#"<rect width="10" height="10" fill="red"/>"#)).unwrap();
    let plain = file.to_str().unwrap().to_string();
    let mut names = vec![plain.clone(), format!("file:///{}", plain.replace('\\', "/"))];
    if cfg!(windows) {
        names.push(format!(r"\\?\GLOBALROOT\??\{plain}"));
        names.push(format!(r"\\.\{plain}"));
    }
    // The default of `usvg` does open it: the file would show if this crate did.
    let shown = svg(r#"width="10" height="10""#, &format!(r#"<image href="{plain}" width="10" height="10"/>"#));
    let tree = Tree::from_str(&shown, &Options::default(), &Resolvers::default()).unwrap();
    assert!(tree.root().has_children(), "the check of this test itself");
    for name in names {
        for inner in [
            format!(r#"<image href="{name}" width="10" height="10"/>"#),
            format!(r#"<image xlink:href="{name}" width="10" height="10"/>"#),
            format!(r##"<filter id="f"><feImage href="{name}"/></filter><rect width="10" height="10" fill="none" filter="url(#f)"/>"##),
            format!(r##"<use href="{name}"/><use xlink:href="{name}#a"/>"##),
            format!(r#"<style>@import "{name}"; rect{{fill:url("{name}#a")}}</style><rect width="10" height="10"/>"#),
            format!(r#"<rect width="10" height="10" fill="url({name}#a)" mask="url({name}#a)" clip-path="url({name}#a)"/>"#),
        ] {
            let d = ten(&inner);
            assert!(!d.pixels.chunks(4).any(|p| p == RED), "{inner}");
            assert_eq!(d.without_pictures, inner.contains("<image") || inner.contains("<feImage"), "{inner}");
        }
        for dtd in [
            format!(r#"<!DOCTYPE svg [<!ENTITY e SYSTEM "{name}">]>"#),
            format!(r#"<!DOCTYPE svg [<!ENTITY % e SYSTEM "{name}"> %e;]>"#),
            format!(r#"<!DOCTYPE svg SYSTEM "{name}">"#),
        ] {
            for inner in ["", "&e;"] {
                // left out, or damaged: never its content
                if let Ok(d) = own(&format!("{dtd}{}", svg(r#"width="10" height="10""#, inner))) {
                    assert!(d.pixels.iter().all(|b| *b == 0), "{dtd}{inner}");
                }
            }
        }
    }
    std::fs::remove_file(&file).unwrap();
}

#[test]
fn a_picture_inside_the_file_is_left_out_and_said() {
    let d = ten(r#"<image width="10" height="10" href="data:image/svg+xml;utf8,&lt;svg/>"/>"#);
    assert!(d.without_pictures && d.pixels.iter().all(|b| *b == 0));
}

// ---- hostile files

#[test]
fn deep_nesting_is_refused() {
    let deep = |n: usize| svg(r#"width="9" height="9""#, &format!("{}{}", "<g>".repeat(n), "</g>".repeat(n)));
    assert!(own(&deep(MAX_DEPTH - 5)).is_ok());
    assert!(refused(&deep(MAX_DEPTH + 1)).contains("too deep"));
    assert!(refused(&deep(200_000)).contains("too deep"));
    // the same by references
    let chain: String = (0..500).map(|n| format!(r##"<g id="a{n}"><use href="#a{}"/></g>"##, n + 1)).collect();
    assert!(refused(&svg(r#"width="9" height="9""#, &chain)).contains("too deep"));
}

#[test]
fn a_bomb_of_entities_is_refused() {
    let mut dtd = String::from(r#"<!ENTITY a0 "xxxxxxxxxxxxxxxxxxxx">"#);
    for n in 1..9 {
        dtd += &format!(r#"<!ENTITY a{n} "{}">"#, format!("&a{};", n - 1).repeat(10));
    }
    let text = format!("<!DOCTYPE svg [{dtd}]>{}", svg(r#"width="9" height="9""#, "<text>&a8;</text>"));
    assert!(own(&text).is_err());
    let text = format!(r#"<!DOCTYPE svg [<!ENTITY a "&a;">]>{}"#, svg(r#"width="9" height="9""#, "<text>&a;</text>"));
    assert!(own(&text).is_err());
}

#[test]
fn a_bomb_of_references_is_refused() {
    let mut inner = String::from(r#"<g id="a0"><rect width="1" height="1"/></g>"#);
    for n in 1..12 {
        inner += &format!(r#"<g id="a{n}">{}</g>"#, format!(r##"<use href="#a{}"/>"##, n - 1).repeat(10));
    }
    assert!(refused(&svg(r#"width="9" height="9""#, &inner)).contains("references grow"));
    // a marker on every point of a long line, and a pattern in a pattern
    let line = "0 0 1 1 ".repeat(5000);
    let mark = format!(
        r##"<marker id="m" markerWidth="1" markerHeight="1">{}</marker><polyline points="{line}" marker-mid="url(#m)"/>"##,
        "<rect/>".repeat(1000)
    );
    assert!(refused(&svg(r#"width="9" height="9""#, &mark)).contains("references grow"));
    let mut inner = String::new();
    for n in 1..9 {
        let fill = format!(r##"<rect width="1" height="1" fill="url(#p{})"/>"##, n - 1);
        inner += &format!(r#"<pattern id="p{n}" width="1" height="1">{}</pattern>"#, fill.repeat(20));
    }
    inner += r##"<pattern id="p0" width="1" height="1"><rect/></pattern><rect width="9" height="9" fill="url(#p8)"/>"##;
    assert!(refused(&svg(r#"width="9" height="9""#, &inner)).contains("references grow"));
}

#[test]
fn a_file_that_refers_to_itself_ends() {
    for inner in [
        r##"<g id="a"><use href="#a"/></g>"##,
        r##"<g id="a"><use href="#b"/></g><g id="b"><use href="#a"/></g>"##,
        r##"<pattern id="p" width="1" height="1"><rect width="1" height="1" fill="url(#p)"/></pattern><rect width="9" height="9" fill="url(#p)"/>"##,
        r##"<mask id="m"><rect width="9" height="9" mask="url(#m)"/></mask><rect width="9" height="9" mask="url(#m)"/>"##,
        r##"<linearGradient id="g" href="#g"/><rect width="9" height="9" fill="url(#g)"/>"##,
    ] {
        assert_ne!(own(&svg(r#"width="9" height="9""#, inner)), Err(PANIC.into()), "{inner}");
    }
    let many = r##"<g id="a"><use href="#a"/></g>"##.repeat(1000);
    assert!(refused(&svg(r#"width="9" height="9""#, &many)).contains("refers to itself"));
}

#[test]
fn many_elements_and_large_files_are_refused() {
    let many = svg(r#"width="9" height="9""#, &"<g/>".repeat(MAX_ELEMENTS));
    assert!(refused(&many).contains("elements"));
    assert!(refused(&svg(r#"width="9" height="9""#, &"<!--x-->".repeat(MAX_NODES as usize + 1))).contains("nodes"));
    // ten MiB of nothing
    assert!(refused(&" ".repeat(10 << 20)).contains("more than 8 MiB"));
    assert!(draw(&vec![0; 10 << 20], Wanted::Own, None).is_err());
    // and eight, which are read
    let text = svg(r#"width="9" height="9""#, "");
    assert!(own(&(text + &" ".repeat((8 << 20) - 200))).is_ok());
}

#[test]
fn much_text_and_a_slow_style_sheet_are_refused() {
    let text = svg(r#"width="9" height="9""#, &format!("<text>{}</text>", "x".repeat(MAX_CHARS as usize + 1)));
    assert!(refused(&text).contains("too much text"));
    let rule = format!("h {} x{{fill:red}}", "g ".repeat(60));
    let slow = svg(
        r#"width="9" height="9""#,
        &format!("<style>{}</style>{}<x/>{}", rule.repeat(50), "<g>".repeat(150), "</g>".repeat(150)),
    );
    assert!(refused(&slow).contains("style sheet"));
}

#[test]
fn work_and_memory_of_drawing_are_bounded() {
    // each of these layers has the size of the picture, one inside the other
    let layers = format!(r#"{}<rect width="4000" height="4000"/>{}"#, r#"<g opacity=".9">"#.repeat(100), "</g>".repeat(100));
    let text = svg(r#"width="4000" height="4000""#, &layers);
    assert!(refused(&text).contains("too much memory"));
    // small, the same file is drawn
    assert!(draw(text.as_bytes(), Wanted::Fit(100, 100), None).is_ok());
    let filters = format!(
        r##"<filter id="f"><feTurbulence baseFrequency=".1" numOctaves="1000"/></filter>{}"##,
        r##"<rect width="3000" height="3000" filter="url(#f)"/>"##.repeat(200)
    );
    assert!(refused(&svg(r#"width="3000" height="3000""#, &filters)).contains("past a bound"));
    let tile = r##"<pattern id="p" width="1e6" height="1e6" patternUnits="userSpaceOnUse"><rect width="9" height="9"/></pattern><rect width="9" height="9" fill="url(#p)"/>"##;
    assert!(refused(&svg(r#"width="9" height="9""#, tile)).contains("too much memory"));
    // lines that all cross one another: the filler sorts them on every row
    let cross: String = (0..60_000u64).map(|n| format!("L{} {}", n * 7919 % 1000, n * 104_729 % 1000)).collect();
    let cross = svg(r#"width="1000" height="1000""#, &format!(r#"<path d="M0 0{cross}"/>"#));
    assert!(refused(&cross).contains("past a bound: it takes too long to draw"));
    let line = svg(r#"width="9" height="9""#, r#"<path d="M0 0H1e9" stroke="red" stroke-dasharray=".00001"/>"#);
    let _ = own(&line);
}

#[test]
fn a_file_that_is_cut_off_or_no_svg_is_refused() {
    let whole = svg(r#"width="9" height="9""#, r#"<rect width="9" height="9"/><!-- é -->"#);
    for end in 0..whole.len() {
        assert!(draw(&whole.as_bytes()[..end], Wanted::Own, None).is_err(), "{end}");
    }
    for text in ["", "<html/>", "hello", "\u{feff}", "<svg xmlns='http://www.w3.org/2000/svg' width='0' height='5'/>"] {
        assert!(own(text).is_err(), "{text}");
    }
    assert!(draw(b"\x1f\x8b\x08\0", Wanted::Own, None).unwrap_err().contains("UTF-8"));
}

#[test]
fn scripts_and_links_do_nothing() {
    let d = ten(r##"<script>x()</script><a href="mailto:x"><rect width="10" height="10" fill="red" onclick="x()"/></a>
        <rect width="10" height="10" fill="none"><animate attributeName="fill" to="blue"/></rect>"##);
    assert_eq!(d.at(5, 5), RED);
    assert!(!d.without_pictures);
}

#[test]
fn values_no_picture_has_do_not_panic() {
    for value in ["NaN", "1e39", "-1e39", "1e-39", "", "99999999999999999999", "-5", "50%", "1e9em"] {
        let answer = own(&svg(
            &format!(r#"viewBox="0 0 {value} 10" width="10" height="10""#),
            &format!(
                r##"<filter id="f"><feGaussianBlur stdDeviation="{value}"/><feOffset dx="{value}"/><feMorphology radius="{value}"/></filter>
                <rect x="{value}" width="{value}" height="5" rx="{value}" transform="scale({value}) rotate(10)" filter="url(#f)"/>
                <circle r="{value}" stroke="red" stroke-width="{value}" stroke-dasharray="{value} 1"/>
                <text font-size="{value}" x="{value}" letter-spacing="{value}">a b</text>
                <path d="M{value} 0A{value} 5 0 0 0 5 {value}"/>"##
            ),
        ));
        assert_ne!(answer, Err(PANIC.into()), "{value}");
        assert_ne!(answer, Err(late()), "{value}");
    }
}

#[test]
fn numbers_that_make_endless_work_are_refused() {
    let nine = |inner: &str| own(&svg(r#"width="9" height="9""#, inner));
    for inner in [
        r#"<path d="M0 0A1e39 5 0 0 0 5 5"/>"#,
        r#"<path d="M0 0A1e-300 1 0 0 0 5 5"/>"#,
        r#"<circle r="1e20"/>"#,
        r#"<circle style="r:1e20px"/>"#,
    ] {
        assert!(nine(inner).unwrap_err().contains("past a bound"), "{inner}");
    }
    // the same by sizes that are relative to one another
    let fonts = format!(r#"{}<circle r="1em"/>{}"#, r#"<g font-size="100em">"#.repeat(20), "</g>".repeat(20));
    assert!(nine(&fonts).unwrap_err().contains("sizes grow"));
    let views = format!(r#"{}<circle r="9%"/>{}"#, r#"<svg width="9999%">"#.repeat(20), "</svg>".repeat(20));
    assert!(nine(&views).unwrap_err().contains("sizes grow"));
    let stops = r#"<stop offset="0"/>"#.repeat(MAX_STOPS * 2 + 1);
    assert!(nine(&format!("<linearGradient>{stops}</linearGradient>")).unwrap_err().contains("colours"));
    let spans = format!("<text>{}</text>", "<tspan>words</tspan>".repeat(5000));
    assert!(nine(&spans).unwrap_err().contains("too much text"));
}

#[test]
fn outlines_far_out_are_refused_before_the_filler_sees_them() {
    // This one ends the process when it is drawn: the filler panics, and panics
    // again while it cleans up.
    let far = svg(
        r#"viewBox="0 0 50 50""#,
        r##"<marker id="m" orient="auto"><path d="M0 0L4 2 1e9 4z"/></marker><polyline points="1 1 20 30 40 10" marker-end="url(#m)"/>"##,
    );
    assert!(draw(far.as_bytes(), Wanted::Fit(300, 300), None).unwrap_err().contains("too far out"));
    for inner in [
        r#"<path d="M0 0L9 9 1e8 3z"/>"#,
        r#"<path d="M0 0L9 9" stroke="red" stroke-width="1e8"/>"#,
        r#"<path d="M0 0Q1e8 5 9 9"/>"#,
        r#"<rect width="5" height="5" transform="translate(1e8)"/>"#,
    ] {
        assert!(refused(&svg(r#"width="9" height="9""#, inner)).contains("too far out"), "{inner}");
    }
    // a background larger than the picture is an ordinary thing
    let d = ten(r#"<rect x="-5000" y="-5000" width="10000" height="10000" fill="red"/>"#);
    assert_eq!(d.at(5, 5), RED);
}

// ---- time, and a panic

#[test]
fn a_time_that_is_over_is_a_refusal() {
    let text = svg(r#"width="9" height="9""#, "");
    assert_eq!(draw(text.as_bytes(), Wanted::Own, Some(Duration::ZERO)).unwrap_err(), late());
    let clock = Clock(Some(Instant::now()));
    assert_eq!(work(text.as_bytes(), Wanted::Own, &clock).unwrap_err(), late());
}

#[test]
fn a_panic_is_a_refusal_and_the_next_one_draws() {
    let r: Result<(), String> = apart(MAX_TIME, |_| std::panic::resume_unwind(Box::new(1)));
    assert_eq!(r.unwrap_err(), PANIC);
    assert!(own(&svg(r#"width="9" height="9""#, "")).is_ok());
}

mod attacks;

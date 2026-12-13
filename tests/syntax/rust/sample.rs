//! Crate-level docs: exercises every state of the Rust definition.
#![allow(dead_code, unused)]
use std::collections::HashMap;
use std::fmt::{self, Display};

/// A documented struct.
#[derive(Debug, Clone, PartialEq)]
#[serde(rename = "point", default)]
pub struct Point<'a> {
    pub x: f64,
    pub y: f64,
    name: &'a str,
}

/** Block doc comment
    with /* a nested comment */ inside. */
pub enum Shape {
    Circle { r: f32 },
    Rect(u32, u32),
    Empty,
}

/* plain block comment /* nested /* twice */ still */ comment */
const MAX_SIZE: usize = 1_024;
static GREETING: &str = "hello\tworld\n \u{1F600} \x41 \\ \" end";
const MASK: u32 = 0xFF_u32 | 0o17 | 0b1010_0101;

macro_rules! square {
    ($x:expr) => { $x * $x };
}

trait Area {
    fn area(&self) -> f64;
}

impl<'a> Area for Point<'a> {
    fn area(&self) -> f64 {
        0.0
    }
}

impl Display for Shape {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Shape::Circle { r } => write!(f, "circle {r:>5.1} {{literal}} {}", r),
            Shape::Rect(w, h) if *w > 0 => write!(f, "{}x{}", w, h),
            Shape::Empty | _ => write!(f, "empty"),
        }
    }
}

fn longest<'a>(a: &'a str, b: &'a str) -> &'a str {
    if a.len() >= b.len() { a } else { b }
}

fn main() {
    let mut counts: HashMap<String, u64> = HashMap::new();
    let c = 'x';
    let nl = '\n';
    let quote = '\'';
    let uni = '\u{00e9}';
    let bytes = b"byte \x00 string";
    let bc = b'A';
    let raw = r#"raw "quoted" \n not escaped"#;
    let raw2 = r##"two hashes "# still inside
second line of the raw string"##;
    let multi = "line one \
                 continued; \q is bad";
    let f = 3.14_f64 + 2.5e-3 + 1e6 + 7f32;
    let big = 1_000_000u64;
    'outer: for i in 0..10 {
        for j in (0..=i).rev() {
            if j == 3 { continue 'outer; }
            counts.entry(format!("{i}-{j}")).or_insert(0);
        }
    }
    let v = vec![1, 2, 3];
    let s: i32 = v.iter().map(|x| x * 2).sum();
    println!("{} {:?} {}", s, v, square!(4));
    let t = (1, 2.0);
    let _ = t.0 + t.1 as i32;
    let ok: Result<u8, String> = Ok(1);
    if let Some(n) = Some(5) { assert!(n > 4, "n was {}", n); }
    unsafe { let p = &mut counts as *mut _; }
}

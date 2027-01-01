use std::time::{Duration, Instant};

use super::*;

const UNIX: Place = Place { case_blind: false, flavor: Flavor::Unix };
const WINDOWS: Place = Place { case_blind: true, flavor: Flavor::Windows };

fn texts(names: &[&str]) -> Vec<Text> {
    names.iter().map(|n| Text::from(*n)).collect()
}

/// The new names, with the status where it is not `ok`.
fn made(names: &[&str], existing: &[&str], place: Place, rules: &Rules) -> Vec<String> {
    plan(&texts(names), &Text::from("folder"), &texts(existing), place, rules, &Limits::default())
        .unwrap()
        .into_iter()
        .map(|p| match (p.status, p.why) {
            (Status::Ok, None) => p.new.to_string_lossy(),
            (status, None) => format!("{} ({})", p.new, status.as_str()),
            (status, Some(why)) => format!("{} ({} {why})", p.new, status.as_str()),
        })
        .collect()
}

fn one(name: &str, rules: Rules) -> String {
    made(&[name], &[], UNIX, &rules).remove(0)
}

fn masks(name: &str, ext: &str) -> Rules {
    Rules { name: Text::from(name), ext: Text::from(ext), ..Rules::default() }
}

fn swap(search: &str, replace: &str, regex: bool) -> Rules {
    Rules { search: Text::from(search), replace: Text::from(replace), regex, ..Rules::default() }
}

#[test]
fn the_masks() {
    let of = |mask: &str| one("abcdef.txt", masks(mask, "[E]"));
    for (mask, want) in [
        ("x[N]", "xabcdef.txt"),
        ("[N2-3]", "bc.txt"),
        ("[N2]", "b.txt"),
        ("[N5-]", "ef.txt"),
        ("[N-2]", "ab.txt"),
        ("[N-]x", "abcdefx.txt"),
        ("[N4-99]", "def.txt"),
        ("x[N9]", "x.txt"),
        ("x[N0]", "x.txt"),
        ("[N0-2]", "ab.txt"),
        ("[N3-2]x", "x.txt"),
        ("x[N99999999999999999999999]", "x.txt"),
        ("[E]-[E1]", "txt-t.txt"),
        ("[P]_[N1]", "folder_a.txt"),
        ("[[]N[]]", "[N].txt"),
        ("[[]N]", "[N].txt"),
        // what is no token stays
        ("[n][X][N", "[n][X][N.txt"),
        ("[C1][N1--2]", "[C1][N1--2].txt"),
        ("[[N1]", "[a.txt"),
    ] {
        assert_eq!(of(mask), want, "{mask}");
    }
    assert_eq!(one("a.txt", masks("[N]", "[E]x")), "a.txtx");
    assert_eq!(one("a.txt", masks("[N]", "")), "a");
    assert_eq!(one("a", masks("[N]-[C]", "[E]")), "a-1");
    // the extension follows the last dot, but not the first character
    assert_eq!(one(".bashrc", masks("[N]", "x")), ".bashrc.x");
    assert_eq!(one("a.tar.gz", masks("[N]!", "[E]")), "a.tar!.gz");
    assert_eq!(one("a.", masks("[N]", "x")), "a.x");
    // characters, not bytes
    assert_eq!(one("\u{4e2d}\u{1f600}\u{e4}.x", masks("[N2-3]", "[E]")), "\u{1f600}\u{e4}.x");
}

#[test]
fn the_counter() {
    let rules = Rules { start: 9, step: 3, width: 3, ..masks("[C]", "[E]") };
    assert_eq!(made(&["a", "b.x", "c"], &[], UNIX, &rules), ["009", "012.x", "015"]);
    let down = Rules { start: 1, step: -1, width: 3, ..masks("[C]", "") };
    assert_eq!(made(&["a", "b", "c"], &[], UNIX, &down), ["001", "000", "-01"]);
}

#[test]
fn search_and_replace() {
    assert_eq!(one("a.b.c", swap("b", "X", false)), "a.X.c");
    // over the whole new name, extension and all; as it is, not as a pattern
    assert_eq!(one("a.b.c", swap(".", "-", false)), "a-b-c");
    assert_eq!(one("aBAb", swap("ab", r"\1", false)), "aBAb (same)");
    assert_eq!(one("aBAb", Rules { ignore_case: true, ..swap("ab", r"\1", false) }), r"\1\1");
    assert_eq!(one("img_12-34.jpg", swap(r"(\d+)-(?P<b>\d+)", r"\g<b>_\1", true)), "img_34_12.jpg");
    assert_eq!(one("ab", swap("(a)(b)", r"\g<2>\g<0>\\\2", true)), r"bab\b");
    assert_eq!(one("abc", swap("b*", "-", true)), "-a-c-");
    assert_eq!(one("ab", swap("(x)?a", r"[\1]", true)), "[]b");
    assert_eq!(one("aaa", swap("^a", "b", true)), "baa");
    // `^` is the start of the name, and a name can have a line break
    assert_eq!(one("a\na", swap("^a", "b", true)), "b\na");
    // the search sees the names the masks made, and the case comes last
    let all = Rules { case: Case::Upper, ..Rules { name: Text::from("x[N]"), ..swap("xa", "ya", false) } };
    assert_eq!(one("ab.txt", all), "YAB.txt");
    assert_eq!(one("a b", swap(r"(\w) (\w)", r"\2\ \1", true)), r"b\ a");
}

#[test]
fn errors_of_the_rules() {
    let error = |rules: Rules| {
        let e = plan(&texts(&["a"]), &Text::new(), &[], UNIX, &rules, &Limits::default()).unwrap_err();
        (e.code.as_str().to_string(), e.detail.unwrap_or_default())
    };
    let is = |code: &str, detail: &str| (code.to_string(), detail.to_string());
    assert_eq!(error(swap("a(", "", true)), is("invalid-pattern", "position 1: unclosed group"));
    assert_eq!(error(swap(r"(\w{1000}){1000}", "", true)).0, "pattern-too-large");
    for (replace, detail) in [
        (r"x\1", "position 1: no such group"),
        (r"\g<n>", "position 0: no such group"),
        (r"\g<7>", "position 0: no such group"),
        (r"\g<99999999999999999999999>", "position 0: no such group"),
        (r"\g<n", "position 0: no > after \\g<"),
        (r"ab\", "position 2: a backslash at the end"),
        (r"\n", "position 0: a backslash that means nothing"),
        (r"\0", "position 0: a backslash that means nothing"),
    ] {
        assert_eq!(error(swap("a", replace, true)), is(INVALID_REPLACEMENT, detail), "{replace}");
        // without `regex` it is a text like any other
        assert!(plan(&texts(&["a"]), &Text::new(), &[], UNIX, &swap("a", replace, false), &Limits::default()).is_ok());
    }
}

#[test]
fn letters() {
    let cased = |name: &str, case: Case, ext_case: Case| one(name, Rules { case, ext_case, ..Rules::default() });
    assert_eq!(cased("aB cD.TxT", Case::Upper, Case::Lower), "AB CD.txt");
    assert_eq!(cased("aB  cD-e.TxT", Case::Title, Case::Keep), "Ab  Cd-e.TxT");
    assert_eq!(cased("aB cD.TxT", Case::First, Case::First), "Ab cd.Txt");
    assert_eq!(cased("AB.C", Case::Lower, Case::Keep), "ab.C");
    assert_eq!(cased("stra\u{df}e", Case::Upper, Case::Keep), "STRASSE");
    assert_eq!(cased("\u{159}a", Case::First, Case::Keep), "\u{158}a");
}

#[test]
fn collisions() {
    let to = |name: &str| masks(name, "[E]");
    // two new names that are the same, by case too where the place is blind
    assert_eq!(made(&["a1", "a2"], &[], UNIX, &to("[N1]")), ["a (dup)", "a (dup)"]);
    assert_eq!(made(&["ax", "Ay"], &[], UNIX, &to("[N1]")), ["a", "A"]);
    assert_eq!(made(&["ax", "Ay"], &[], WINDOWS, &to("[N1]")), ["a (dup)", "A (dup)"]);
    // one that an entry has which stays; the entries of the list may be in it
    assert_eq!(made(&["ax", "bx"], &["ax", "bx", "a", "B"], UNIX, &to("[N1]")), ["a (exists)", "b"]);
    assert_eq!(made(&["ax", "bx"], &["ax", "bx", "a", "B"], WINDOWS, &to("[N1]")), ["a (exists)", "b (exists)"]);
    // an exchange and a chain are none
    let exchange = swap("(.)(.)", r"\2\1", true);
    assert_eq!(made(&["ab", "ba"], &["ab", "ba"], UNIX, &exchange), ["ba", "ab"]);
    let chain = Rules { start: 2, ..to("[C]") };
    assert_eq!(made(&["1", "2", "3"], &["1", "2", "3"], UNIX, &chain), ["2", "3", "4"]);
    assert_eq!(made(&["1", "2", "3"], &["1", "2", "3", "4"], UNIX, &chain), ["2", "3", "4 (exists)"]);
    // a name that stays and that another one wants
    assert_eq!(made(&["ab", "a"], &["ab", "a"], UNIX, &to("[N1]")), ["a (dup)", "a (same)"]);
    // another spelling of its own name
    assert_eq!(made(&["ab"], &["ab"], WINDOWS, &Rules { case: Case::Upper, ..Rules::default() }), ["AB"]);
    // one letter with two small forms: the safe side
    assert_eq!(made(&["1"], &["\u{17f}"], WINDOWS, &to("s")), ["s (exists)"]);
    // a name that cannot be does not collide
    assert_eq!(made(&["a", "b"], &[], UNIX, &to("x/y")), ["x/y (invalid invalid-name)", "x/y (invalid invalid-name)"]);
}

#[test]
fn names_that_cannot_be() {
    let to = |name: &str, place: Place| made(&["a.x"], &[], place, &masks(name, "")).remove(0);
    for name in ["", ".", "..", "a/b", "a\0"] {
        assert_eq!(to(name, UNIX), format!("{name} (invalid invalid-name)"));
        assert!(to(name, WINDOWS).ends_with("(invalid invalid-name)"));
    }
    for name in ["a:b", "a\\b", "nul", "COM1.txt", "a.", "a ", "a?"] {
        assert_eq!((to(name, UNIX), to(name, WINDOWS)), (name.to_string(), format!("{name} (invalid invalid-name)")));
    }
    // 255 bytes on Unix, 255 units on Windows
    let long = "\u{4e2d}".repeat(85);
    assert_eq!((to(&long, UNIX), to(&long, WINDOWS)), (long.clone(), long.clone()));
    let long = format!("{long}a");
    assert_eq!((to(&long, UNIX), to(&long, WINDOWS)), (format!("{long} (invalid name-too-long)"), long.clone()));
    let long = "\u{4e2d}".repeat(256);
    assert_eq!(to(&long, WINDOWS), format!("{long} (invalid name-too-long)"));
    // a name that has no end is not made
    let rules = Rules { replace: Text::from("x".repeat(4000)), ..swap("", "", true) };
    let rules = Rules { search: Text::from("a"), ..rules };
    assert_eq!(one(&"a".repeat(200), rules), format!("{} (invalid name-too-long)", "a".repeat(200)));
}

/// A name that got longer than any name is shown up to `MAX_MADE` bytes; one
/// that is longer yet is not made, and the old one stands there.
#[test]
fn how_long_a_name_is_made() {
    let last = |rules: &Rules, old: &str| {
        let row = plan(&texts(&[old]), &Text::new(), &[], UNIX, rules, &Limits::default()).unwrap().remove(0);
        assert_eq!((row.status, row.why), (Status::Invalid, Some(TOO_LONG)));
        row.new.as_bytes().len()
    };
    assert_eq!(MAX_MADE, 65536);
    // by the masks: 64 letters, 1024 times
    let old = "a".repeat(64);
    assert_eq!(last(&masks(&"[N]".repeat(1024), ""), &old), 65536);
    assert_eq!(last(&masks(&format!("{}x", "[N]".repeat(1024)), ""), &old), 64);
    // by a replacement: 4096 bytes for each of 16 letters
    let rules = |with: &str| Rules { replace: Text::from(with), ..swap("a", "", true) };
    assert_eq!(last(&rules(&"x".repeat(4096)), &"a".repeat(16)), 65536);
    assert_eq!(last(&rules(&"x".repeat(4096)), &format!("{}a", "a".repeat(16))), 17);
}

/// A pattern of bytes that takes a character apart: what is left of it is no
/// text, and that is what the row says.
#[test]
fn a_character_taken_apart() {
    let row = |name: &str, search: &str, replace: &str| {
        let r = plan(&texts(&[name]), &Text::new(), &[], UNIX, &swap(search, replace, true), &Limits::default()).unwrap().remove(0);
        (r.new.to_string_lossy(), r.status, r.why)
    };
    let is = |new: &str, status: Status, why: Option<&'static str>| (new.to_string(), status, why);
    assert_eq!(row("\u{e9}", r"(?-u:\xc3)", ""), is("\u{e9}", Status::Invalid, Some(NOT_TEXT)));
    assert_eq!(row("a\u{e9}b", r"(?-u:\xa9)", "x"), is("a\u{e9}b", Status::Invalid, Some(NOT_TEXT)));
    // both of its bytes are a character
    assert_eq!(row("a\u{e9}b", r"(?-u:\xc3\xa9)", "x"), is("axb", Status::Ok, None));
}

/// Names that are no text (a byte that is no UTF-8, half a pair) come out
/// as they went in.
#[test]
fn names_that_are_no_text() {
    let odd = Text::from_code_points([0x61, 0xDCFF, 0x62, 0x2E, 0xD800]);
    let rows = plan(&[odd.clone()], &Text::new(), &[], UNIX, &masks("[N]-[N2]", "[E]"), &Limits::default()).unwrap();
    assert_eq!(rows[0].new.chars().collect::<Vec<_>>(), [0x61, 0xDCFF, 0x62, 0x2D, 0xDCFF, 0x2E, 0xD800]);
    let rows = plan(&[odd], &Text::new(), &[], WINDOWS, &swap("b", "c", false), &Limits::default()).unwrap();
    assert_eq!(rows[0].new.chars().collect::<Vec<_>>(), [0x61, 0xDCFF, 0x63, 0x2E, 0xD800]);
}

#[test]
fn rules_from_pairs() {
    let pair = |k: &str, v: Value| (k.to_string(), v);
    let word = |s: &str| Value::Text(Text::from(s));
    let r = Rules::parse(&[
        pair("name", word("n")),
        pair("ext", word("e")),
        pair("search", word("s")),
        pair("replace", word("r")),
        pair("regex", Value::Bool(true)),
        pair("ignore_case", Value::Bool(true)),
        pair("case", word("title")),
        pair("ext_case", word("first")),
        pair("start", Value::Int(-5)),
        pair("step", Value::Int(2)),
        pair("width", Value::Int(4)),
    ])
    .unwrap();
    assert_eq!((r.name, r.ext, r.search, r.replace), ("n".into(), "e".into(), "s".into(), "r".into()));
    assert_eq!((r.regex, r.ignore_case, r.case, r.ext_case, r.start, r.step, r.width), (true, true, Case::Title, Case::First, -5, 2, 4));
    for (k, v) in [
        ("nosuch", word("x")),
        ("name", Value::Int(1)),
        ("name", word(&"x".repeat(MAX_MASK + 1))),
        ("case", word("camel")),
        ("width", Value::Int(0)),
        ("width", Value::Int(33)),
        ("start", Value::Int(i128::MAX)),
        ("start", Value::Int(1_000_000_000_001)),
        ("start", Value::Int(-1_000_000_000_001)),
        ("step", Value::Int(1_000_000_001)),
        ("step", Value::Int(-1_000_000_001)),
        ("regex", word("yes")),
    ] {
        assert_eq!(Rules::parse(&[pair(k, v)]).unwrap_err().code, Code::InvalidArgument, "{k}");
    }
    for sign in [1, -1] {
        let r = Rules::parse(&[pair("start", Value::Int(sign * 1_000_000_000_000)), pair("step", Value::Int(sign * 1_000_000_000))]).unwrap();
        assert_eq!((r.start as i128, r.step as i128), (sign * 1_000_000_000_000, sign * 1_000_000_000));
    }
}

/// Made-up rules, by their pieces: nothing panics, and what comes out keeps
/// its word: an `ok` name can be, is new, and is nobody else's.
#[test]
fn no_rules_panic() {
    const PIECES: &[&str] = &[
        "[N]", "[E]", "[C]", "[P]", "[N2-3]", "[N", "[[]", "[]]", "[", "]", "-", "1", "0", "[E-1]", "a", ".", "/", " ", "\\", "\\1", "\\g<1>", "\\g<", "(", ")", "(.)", "*", "+", "^", "$", "\u{4e2d}", "|", "?",
        "\\w", "\\b", "x{0,3}", "NUL", ":", "\0", "",
    ];
    let mut seed = 0x1234_5678_9ABC_DEF1u64;
    let mut next = |n: usize| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % n as u64) as usize
    };
    let cases = [Case::Keep, Case::Lower, Case::Upper, Case::Title, Case::First];
    let names = texts(&["a.txt", "A.TXT", "b", ".c", "\u{e4} \u{4e2d}.x.y", "z."]);
    let (began, mut ok, mut refused) = (Instant::now(), 0, 0);
    while began.elapsed() < Duration::from_secs(3) || ok <= 1000 || refused <= 100 {
        let mut any = |most: usize| -> Text { (0..next(most)).map(|_| PIECES[next(PIECES.len())]).collect::<String>().into() };
        let (name, ext, search, replace) = (any(4), any(3), any(6), any(4));
        let rules = Rules {
            name,
            ext,
            search,
            replace,
            regex: next(2) == 0,
            ignore_case: next(2) == 0,
            case: cases[next(5)],
            ext_case: cases[next(5)],
            start: [1, -1, i64::MAX, i64::MIN][next(4)],
            step: [1, 0, -7, i64::MAX][next(4)],
            width: 1 + next(MAX_WIDTH),
        };
        let place = [UNIX, WINDOWS][next(2)];
        let existing = texts(&["a.txt", "1", "b.b"]);
        match plan(&names, &Text::from("p"), &existing, place, &rules, &Limits::default()) {
            Err(e) => {
                assert!(matches!(e.code.as_str(), "invalid-pattern" | "pattern-too-large" | INVALID_REPLACEMENT), "{rules:?}: {e}");
                refused += 1;
            }
            Ok(rows) => {
                assert_eq!(rows.len(), names.len());
                for (i, row) in rows.iter().enumerate() {
                    assert_eq!((row.old == row.new, row.why.is_some()), (row.status == Status::Same || (row.old == row.new && row.status == Status::Invalid), row.status == Status::Invalid), "{rules:?}");
                    if row.status == Status::Ok {
                        ok += 1;
                        assert!(check_entry_name(&row.new, place.flavor).is_ok());
                        let key = place.key(&row.new);
                        let others = rows.iter().enumerate().filter(|(j, r)| *j != i && r.status != Status::Invalid);
                        assert!(others.into_iter().all(|(_, r)| place.key(&r.new) != key), "{rules:?}");
                    }
                }
            }
        }
    }
    assert!(ok > 1000 && refused > 100, "{ok} {refused}");
}

fn too_long() -> (&'static str, String) {
    (pattern::PATTERN_TOO_LARGE, "the pattern takes too long for these names".to_string())
}

fn planned(names: &[Text], rules: &Rules, budget: Duration, stop: &Control) -> std::result::Result<Vec<Planned>, (&'static str, String)> {
    let limits = Limits { budget, stop: stop.clone() };
    plan(names, &Text::new(), &[], UNIX, rules, &limits).map_err(|e| (e.code.as_str(), e.detail.unwrap_or_default()))
}

/// No pattern is refused for what it looks like, and none goes on when its time
/// is over.
#[test]
fn a_pattern_has_its_time() {
    let names: Vec<Text> = (0..300).map(|n| Text::from(format!("{}-{n:04}", "a\u{e4}-".repeat(40)))).collect();
    let go = Control::new();
    let optional = "a?".repeat(2000) + "b";
    for search in [r"[^-]{1,60}-", r"(.{1,100})-(.{1,100})", r"[0-9a-f]{32}", r".{0,40}x", r".{0,250}x", r"(\w+)-(\w+)", ".", "a.*b|a", "a(a?){100}b|a", &optional] {
        let rules = Rules { ignore_case: true, ..swap(search, "x", true) };
        assert_eq!(planned(&names, &rules, Duration::MAX, &go).map(|rows| rows.len()), Ok(names.len()), "{search}");
        assert_eq!(planned(&names, &rules, Duration::ZERO, &go), Err(too_long()), "{search}");
    }
    assert_eq!(planned(&names, &swap("a", "x", false), Duration::ZERO, &go), Err(too_long()));
    // the time is that of a pattern
    assert_eq!(planned(&names, &masks("[N]x", "[E]"), Duration::ZERO, &go).map(|rows| rows.len()), Ok(names.len()));
    // whoever gives up ends both
    go.cancel();
    for rules in [swap("a", "x", true), masks("[N]x", "[E]")] {
        assert_eq!(planned(&names, &rules, Duration::MAX, &go).unwrap_err().0, "cancelled");
    }
}

/// It is asked after each match, so that a name with many of them is no whole.
#[test]
fn a_name_can_be_given_up() {
    let p = pattern::compile("a", PatternRules::default()).unwrap();
    let mut asked = 0;
    let _ = replaced(&Text::from("a".repeat(200)), &p, &[], &mut || {
        asked += 1;
        asked < 3
    });
    assert_eq!(asked, 3);
    // the last match of the last name: the plan is not whole
    let stop = Control::new();
    let last = std::cell::Cell::new(0);
    let made = replaced(&Text::from("aba"), &p, &[], &mut || {
        last.set(last.get() + 1);
        if last.get() == 2 {
            stop.cancel();
        }
        !stop.is_cancelled()
    });
    assert_eq!((made, last.get()), (Ok(Text::from("b")), 2));
}

/// What one match may cost has bounds: how long the name is, and how much room
/// the groups take that the replacement asks for.
#[test]
fn what_one_match_may_cost() {
    let go = Control::new();
    let old = [Text::from("a".repeat(255))];
    let of = |times: usize| Rules { name: "[N]".repeat(times).into(), ..swap(".+", "x", true) };
    assert_eq!(planned(&old, &of(4), Duration::MAX, &go).unwrap()[0].new, Text::from("x"));
    let row = planned(&old, &of(5), Duration::MAX, &go).unwrap().remove(0);
    assert_eq!((row.new, row.why), (old[0].clone(), Some(TOO_LONG)));
    let many = "(a?)".repeat(8000);
    assert_eq!(planned(&old, &swap(&many, "\\1", true), Duration::MAX, &go).unwrap_err(), (pattern::PATTERN_TOO_LARGE, "the pattern has too many groups for its size".to_string()));
    assert_eq!(planned(&old, &swap(&many, "x", true), Duration::MAX, &go).unwrap()[0].new, Text::from("x"));
    assert_eq!(planned(&old, &swap(&"(a?)".repeat(100), "\\g<100>-", true), Duration::MAX, &go).unwrap()[0].new, Text::from("a-a--"));
}

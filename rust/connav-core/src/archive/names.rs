//! The names in an archive: from the bytes of a member name to the names of
//! folders and an entry, or to the reason why there are none.
//!
//! A member name is text of whoever made the archive. It becomes a place in
//! the tree of the archive only through `parts`, which refuses every name
//! that could mean a place outside: an absolute one, one with `..`, one with
//! a drive letter, one of the form `\\server\share`, one with a NUL. What a
//! name may be on the system it is copied to is checked there, by
//! `Dir::check_name`, like every other name.

use super::{MAX_DEPTH, MAX_NAME};
use crate::text::Text;

/// The codes a member is left out with (`ArchiveFacts::left_out`).
pub const UNSAFE_NAME: &str = "unsafe-name";
/// Two members want one name, and one of them is a folder.
pub const NAME_CLASH: &str = "name-clash";
/// The name is too long, or too many folders deep.
pub const NAME_LIMIT: &str = "limit";

/// Is `s` the start of a path with a drive letter (`C:`)?
fn drive(s: &[u8]) -> bool {
    s.len() >= 2 && s[0].is_ascii_alphabetic() && s[1] == b':'
}

/// The names of `name` from the archive's root down; none for the root
/// itself (`./`). `back`: a backslash separates too (a zip made on Windows
/// by a program that does not follow the format).
pub fn parts(name: &Text, back: bool) -> Result<Vec<Text>, &'static str> {
    let mut bytes = name.as_bytes().to_vec();
    if bytes.len() > MAX_NAME {
        return Err(NAME_LIMIT);
    }
    if back {
        bytes.iter_mut().filter(|b| **b == b'\\').for_each(|b| *b = b'/');
    }
    if bytes.contains(&0) || matches!(bytes.first(), Some(b'/' | b'\\')) {
        return Err(UNSAFE_NAME);
    }
    let mut out: Vec<Text> = Vec::new();
    for part in bytes.split(|&b| b == b'/') {
        if part.is_empty() || part == b"." {
            continue;
        }
        // a backslash is a character of a name on Unix and a separator on
        // Windows: ".." between two of them is refused on both
        if part.split(|&b| b == b'\\').any(|p| p == b"..") || (out.is_empty() && drive(part)) {
            return Err(UNSAFE_NAME);
        }
        if out.len() as u32 >= MAX_DEPTH {
            return Err(NAME_LIMIT);
        }
        // cut at characters of one byte, so every part is a text again
        out.push(Text::from_generalized(part).ok_or(UNSAFE_NAME)?);
    }
    Ok(out)
}

/// The steps of a link's text, for a link that may be followed or made:
/// None when the text is absolute in any of the forms above. `..` is a step.
pub fn steps(text: &Text) -> Option<Vec<Text>> {
    let bytes = text.as_bytes();
    if bytes.is_empty() || bytes.contains(&0) || matches!(bytes[0], b'/' | b'\\') || drive(bytes) {
        return None;
    }
    bytes.split(|&b| b == b'/').filter(|p| !p.is_empty() && *p != b".").map(Text::from_generalized).collect()
}

/// Does a link with this text, `depth` folders below the folder things are
/// copied into, stay inside that folder whatever else is copied there? Only
/// a text that goes up first and not further than `depth`, and then down,
/// does: a `..` behind a name could lead out through a link of that name.
pub fn stays_inside(text: &Text, depth: u32) -> bool {
    let Some(steps) = steps(text) else { return false };
    let up = steps.iter().take_while(|s| s.as_bytes() == b"..").count();
    // a backslash hides a step from this look on Windows; the names that
    // are left must be single names there (`Dir::check_name`), and here no
    // text with ".." between backslashes passes on any system
    up as u64 <= u64::from(depth) && steps[up..].iter().all(|s| !s.as_bytes().split(|&b| b == b'\\').any(|p| p == b".."))
}

/// The upper half of code page 437, for a zip name without a flag that says
/// it is UTF-8 (APPNOTE.TXT, appendix D: "the original IBM PC character
/// encoding").
const CP437: &str = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■\u{a0}";

/// The text of a zip name. `utf8`: the member says so. Without it, bytes
/// that are UTF-8 are taken as that (what Linux programs write without
/// saying so); else code page 437 for a member made on DOS or Windows, and
/// for any other the bytes as they are.
pub fn zip_text(raw: &[u8], utf8: bool, dos: bool) -> Text {
    if utf8 || raw.is_ascii() || std::str::from_utf8(raw).is_ok() || !dos {
        return Text::from_bytes(raw);
    }
    let upper: Vec<char> = CP437.chars().collect();
    let text: String = raw.iter().map(|&b| if b < 0x80 { b as char } else { upper[usize::from(b) - 0x80] }).collect();
    Text::from(text)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn t(s: &str) -> Text {
        Text::from(s)
    }

    fn joined(s: &str, back: bool) -> Result<String, &'static str> {
        parts(&t(s), back).map(|p| p.iter().map(|n| n.to_string_lossy()).collect::<Vec<_>>().join("|"))
    }

    #[test]
    fn names_that_are_places_in_the_archive() {
        for (name, want) in [("a", "a"), ("a/b/", "a|b"), ("./a//./b", "a|b"), ("./", ""), ("", ""), ("a\\b", "a\\b"), ("..a/b..", "..a|b.."), ("a/c:x", "a|c:x"), ("...", "...")] {
            assert_eq!(joined(name, false).as_deref(), Ok(want), "{name}");
        }
        assert_eq!(joined("a\\b\\", true).as_deref(), Ok("a|b"));
    }

    #[test]
    fn names_that_lead_outside() {
        for name in ["../a", "a/../b", "a/..", "..", "/a", "//./x", "\\a", "\\\\.\\x", "C:/a", "c:\\a", "C:a", "./C:/a", "a\0b", "a/..\\x", "x\\..\\..\\y"] {
            assert_eq!(joined(name, false), Err(UNSAFE_NAME), "{name}");
            assert_eq!(joined(name, true), Err(UNSAFE_NAME), "{name}");
        }
        assert_eq!(joined(&"a".repeat(MAX_NAME + 1), false), Err(NAME_LIMIT));
        assert!(joined(&"a/".repeat(MAX_DEPTH as usize), false).is_ok());
        assert_eq!(joined(&"a/".repeat(MAX_DEPTH as usize + 1), false), Err(NAME_LIMIT));
    }

    #[test]
    fn links_that_stay_inside() {
        for (text, depth) in [("a", 0), ("a/b", 0), ("./a", 0), ("../a", 1), ("../../a/b", 2), ("..", 1), ("a..b", 0)] {
            assert!(stays_inside(&t(text), depth), "{text}");
        }
        for (text, depth) in [("../a", 0), ("../../a", 1), ("/a", 9), ("\\a", 9), ("\\\\.\\x", 9), ("c:/x", 9), ("c:x", 9), ("a/../b", 9), ("a\\..\\..\\x", 9), ("", 9), ("a\0", 9), ("..", 0)] {
            assert!(!stays_inside(&t(text), depth), "{text}");
        }
    }

    #[test]
    fn zip_names_without_a_flag() {
        assert_eq!(zip_text(b"\x81ber", false, true), t("über"));
        assert_eq!(zip_text("über".as_bytes(), false, true), t("über"));
        assert_eq!(zip_text(b"\x81ber", false, false).to_bytes().unwrap(), b"\x81ber");
        assert_eq!(zip_text(b"\xff", false, true), t("\u{a0}"));
        assert_eq!(CP437.chars().count(), 128);
    }
}

//! A location: which provider, and a path inside it.
//!
//! Text form, the only form that crosses to Python and to the state files:
//!
//! ```text
//! C:\dir\file            local, Windows       \\server\share\dir   local, UNC
//! /dir/file              local, Unix
//! zip:C:\a.zip!/dir/x    a member of an archive that is itself at a location
//! tmp:1                  temp panel 1
//! sftp:site/dir/file     a path on the site called "site"
//! scp:site/dir/file      the same, over a session of another kind
//! ftp:site/dir/file      the same, over FTP
//! ```
//!
//! Grammar. A text that starts with `/`, with `\\`, or (Windows) with a
//! drive letter and a colon is local. Otherwise it starts with a scheme:
//! a lower-case ASCII letter, then one or more letters or digits, then a
//! colon. Two characters at least, so a drive letter is never a scheme. What
//! follows the colon is the provider's path:
//!
//! * `file` (local, written without a scheme): an absolute path in this
//!   system's form, normalised by `normalize`: separators made one kind and
//!   single, `.` and `..` resolved by text (as `os.path.abspath` does),
//!   no trailing separator except at a root. On Windows the roots are `X:\`
//!   (letter in upper case) and `\\server\share`; `\\?\X:\..` and
//!   `\\?\UNC\..` are accepted and written without the prefix. Every
//!   character of a name is kept, trailing dots and spaces too: what a
//!   listing shows must open, and `local.rs` reaches such a name through the
//!   `\\?\` form. Drive-relative (`C:dir`), rooted (`\dir`) and relative
//!   texts are not locations; `resolve` turns them into one against a base.
//!   On Windows a colon stands after the drive letter and nowhere else:
//!   `file.txt:stream` and `dir::$INDEX_ALLOCATION` name streams of a file,
//!   which are not files of a folder, and are refused (`invalid-name`) by
//!   `parse`, `resolve` and `join` alike. A server called `?` or `.` is
//!   refused too: `\\?\UNC\?\C:\x` would read as a device path the second
//!   time. On Unix a colon is a character like any other.
//! * nested schemes (`zip`, `tar`): `<outer>!/<member path>`. `<outer>` is the
//!   text of the location of the archive file, the member path uses `/` and
//!   is empty for the archive's root. In both parts every `!` is written
//!   `!!`, so the one `!` that is not doubled and stands before a `/` is the
//!   border. An archive inside an archive nests the same way.
//! * `sftp`, `scp`, `ftp` (`SITES`): `<site>` (the site's start folder) or
//!   `<site>/<absolute path without its first slash>`; `sftp:site/` is the remote root. A site is
//!   one or more of the ASCII letters and digits and of `.`, `_`, `@`, `-`,
//!   and does not start with `-`: nothing that a program which is given the
//!   site could take for an option.
//! * `tmp`: the panel number.
//!
//! All of it is text work: nothing here touches a file system.

use crate::error::{Code, Error, Result};
use crate::text::Text;

/// The scheme of local files. It is never written in a text.
pub const LOCAL: &str = "file";

/// The scheme of remote sites; its path starts with the site's name.
pub const SFTP: &str = "sftp";
/// The scheme of the sites that are reached through a shell (`scpshell.rs`).
pub const SCP: &str = "scp";
/// The scheme of the sites that are reached over FTP (`ftp.rs`).
pub const FTP: &str = "ftp";
/// Every scheme whose path starts with the name of a site.
pub const SITES: &[&str] = &[SFTP, SCP, FTP];

/// Schemes whose path is `<outer location>!/<member path>`.
pub const NESTED: &[&str] = &["zip", "tar"];

/// Which system's path rules a local path follows.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Flavor {
    Windows,
    Unix,
}

impl Flavor {
    #[cfg(windows)]
    pub const NATIVE: Flavor = Flavor::Windows;
    #[cfg(not(windows))]
    pub const NATIVE: Flavor = Flavor::Unix;
}

#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct Location {
    /// The provider id: `file`, `zip`, `tar`, `tmp`, `sftp`, `scp`,
    /// `ftp`.
    pub scheme: String,
    /// The provider's path, normalised (see the module text).
    pub path: Text,
}

/// The longest path any system here takes, in UTF-16 units (Microsoft Learn,
/// "Maximum Path Length Limitation"). Linux has 4096 bytes for one call and no
/// bound for what is gone to from folder to folder; no name in use comes near.
pub const MAX_PATH: usize = 32_767;

const BANG: u32 = '!' as u32;
const SLASH: u32 = '/' as u32;
const BACK: u32 = '\\' as u32;
const COLON: u32 = ':' as u32;

fn invalid(text: &Text, why: &str) -> Error {
    Error::new(Code::InvalidName).with_path(text).with_detail(why)
}

fn text_of(points: &[u32]) -> Text {
    Text::from_code_points(points.iter().copied())
}

fn is_letter(c: u32) -> bool {
    (0x41..=0x5A).contains(&c) || (0x61..=0x7A).contains(&c)
}

/// Is this the name of a site (see the module text)?
fn is_site(p: &[u32]) -> bool {
    let ok = |c: u32| is_letter(c) || (0x30..=0x39).contains(&c) || [0x2E, 0x5F, 0x40, 0x2D].contains(&c);
    !p.is_empty() && p[0] != '-' as u32 && p.iter().all(|&c| ok(c))
}

impl Location {
    /// A local location from an absolute path of this system.
    pub fn local(path: &Text) -> Result<Location> {
        Ok(Location { scheme: LOCAL.to_string(), path: normalize(path, Flavor::NATIVE)? })
    }

    /// Reads a text form (see the module text).
    pub fn parse(text: &Text) -> Result<Location> {
        Location::parse_as(text, Flavor::NATIVE)
    }

    pub fn parse_as(text: &Text, flavor: Flavor) -> Result<Location> {
        let p: Vec<u32> = text.chars().collect();
        if p.contains(&0) {
            return Err(invalid(text, "a NUL character"));
        }
        if is_local_start(&p, flavor) {
            return Ok(Location { scheme: LOCAL.to_string(), path: normalize(text, flavor)? });
        }
        let Some(colon) = scheme_end(&p) else {
            return Err(invalid(text, "not an absolute path and no scheme"));
        };
        let scheme: String = p[..colon].iter().filter_map(|&c| char::from_u32(c)).collect();
        let rest = &p[colon + 1..];
        if scheme == LOCAL {
            return Ok(Location { scheme, path: normalize(&text_of(rest), flavor)? });
        }
        if NESTED.contains(&scheme.as_str()) {
            let Some(border) = find_border(rest) else {
                return Err(invalid(text, "no !/ after the archive"));
            };
            let outer = Location::parse_as(&text_of(&unescape(&rest[..border])), flavor)?;
            let inner = clean_slashes(&unescape(&rest[border + 2..]));
            return Ok(Location::nested_as(&scheme, &outer, &text_of(&inner), flavor));
        }
        // a flat scheme: site or number, then components
        let head_end = rest.iter().position(|&c| c == SLASH).unwrap_or(rest.len());
        if head_end == 0 {
            return Err(invalid(text, "nothing after the scheme"));
        }
        if SITES.contains(&scheme.as_str()) && !is_site(&rest[..head_end]) {
            return Err(invalid(text, "not the name of a site"));
        }
        let mut path = rest[..head_end].to_vec();
        if head_end < rest.len() {
            path.push(SLASH);
            path.extend(clean_slashes(&rest[head_end + 1..]));
        }
        Ok(Location { scheme, path: text_of(&path) })
    }

    /// The location of a member of the archive at `outer`. `inner` is the
    /// member path with `/`, empty for the archive's root.
    pub fn nested(scheme: &str, outer: &Location, inner: &Text) -> Location {
        Location::nested_as(scheme, outer, inner, Flavor::NATIVE)
    }

    fn nested_as(scheme: &str, outer: &Location, inner: &Text, flavor: Flavor) -> Location {
        let mut path = escape(&outer.to_text_as(flavor).chars().collect::<Vec<_>>());
        path.push(BANG);
        path.push(SLASH);
        path.extend(escape(&inner.chars().collect::<Vec<_>>()));
        Location { scheme: scheme.to_string(), path: text_of(&path) }
    }

    /// Is it longer than a path can be (`MAX_PATH`), or for a member the path
    /// of the archive or the one in it? Such a text names nothing.
    pub fn is_too_long(&self) -> bool {
        if !self.path.is_longer(MAX_PATH) {
            return false;
        }
        match self.nested_parts() {
            // (each part is shorter than the whole, so this ends)
            Some((outer, member)) => member.is_longer(MAX_PATH) || outer.is_too_long(),
            None => true,
        }
    }

    /// For a nested scheme: the location of the archive and the member path.
    pub fn nested_parts(&self) -> Option<(Location, Text)> {
        self.nested_parts_as(Flavor::NATIVE)
    }

    fn nested_parts_as(&self, flavor: Flavor) -> Option<(Location, Text)> {
        if !self.is_nested() {
            return None;
        }
        let p: Vec<u32> = self.path.chars().collect();
        let border = find_border(&p)?;
        let outer = Location::parse_as(&text_of(&unescape(&p[..border])), flavor).ok()?;
        Some((outer, text_of(&unescape(&p[border + 2..]))))
    }

    /// For a flat scheme (`sftp`, `scp`, `ftp`, `tmp`): the head (site, panel number) and
    /// the path after it, which starts with `/` or is empty.
    pub fn flat_parts(&self) -> Option<(Text, Text)> {
        if self.is_local() || self.is_nested() {
            return None;
        }
        let p: Vec<u32> = self.path.chars().collect();
        let at = p.iter().position(|&c| c == SLASH).unwrap_or(p.len());
        Some((text_of(&p[..at]), text_of(&p[at..])))
    }

    pub fn is_local(&self) -> bool {
        self.scheme == LOCAL
    }

    pub fn is_nested(&self) -> bool {
        NESTED.contains(&self.scheme.as_str())
    }

    /// The text form.
    pub fn to_text(&self) -> Text {
        self.to_text_as(Flavor::NATIVE)
    }

    fn to_text_as(&self, _flavor: Flavor) -> Text {
        if self.is_local() {
            return self.path.clone();
        }
        let mut t = Text::from(self.scheme.as_str());
        t.push_str(":");
        t.push(&self.path);
        t
    }

    /// Is this the top of its provider (a drive, a share, `/`, the root of
    /// an archive, a site's root or start folder, a temp panel)?
    pub fn is_root(&self) -> bool {
        self.is_root_as(Flavor::NATIVE)
    }

    fn is_root_as(&self, flavor: Flavor) -> bool {
        let p: Vec<u32> = self.path.chars().collect();
        if self.is_local() {
            return root_len(&p, flavor) == p.len();
        }
        if self.is_nested() {
            return find_border(&p).is_some_and(|b| b + 2 == p.len());
        }
        match p.iter().position(|&c| c == SLASH) {
            None => true,
            Some(at) => at + 1 == p.len(),
        }
    }

    /// The last name of the path; empty at a root.
    pub fn name(&self) -> Text {
        self.name_as(Flavor::NATIVE)
    }

    fn name_as(&self, flavor: Flavor) -> Text {
        if self.is_root_as(flavor) {
            return Text::new();
        }
        let p: Vec<u32> = self.path.chars().collect();
        let sep = self.separator(flavor);
        let at = p.iter().rposition(|&c| c == sep).map_or(0, |i| i + 1);
        if self.is_nested() {
            text_of(&unescape(&p[at..]))
        } else {
            text_of(&p[at..])
        }
    }

    fn separator(&self, flavor: Flavor) -> u32 {
        if self.is_local() && flavor == Flavor::Windows {
            BACK
        } else {
            SLASH
        }
    }

    /// The folder this one is in. At the root of an archive: the folder the
    /// archive file is in. None at any other root.
    pub fn parent(&self) -> Option<Location> {
        self.parent_as(Flavor::NATIVE)
    }

    fn parent_as(&self, flavor: Flavor) -> Option<Location> {
        if self.is_root_as(flavor) {
            if self.is_nested() {
                return self.nested_parts_as(flavor)?.0.parent_as(flavor);
            }
            return None;
        }
        let p: Vec<u32> = self.path.chars().collect();
        let sep = self.separator(flavor);
        let at = p.iter().rposition(|&c| c == sep)?;
        let floor = if self.is_local() {
            root_len(&p, flavor)
        } else if self.is_nested() {
            find_border(&p)? + 2
        } else {
            p.iter().position(|&c| c == SLASH)? + 1
        };
        let cut = at.max(floor);
        Some(Location { scheme: self.scheme.clone(), path: text_of(&p[..cut]) })
    }

    /// This folder's entry called `name`. `name` is one name: not empty, not
    /// `.` or `..`, without a separator or a NUL.
    pub fn join(&self, name: &Text) -> Result<Location> {
        self.join_as(name, Flavor::NATIVE)
    }

    fn join_as(&self, name: &Text, flavor: Flavor) -> Result<Location> {
        let n: Vec<u32> = name.chars().collect();
        let sep = self.separator(flavor);
        let dots = n.iter().all(|&c| c == '.' as u32) && n.len() <= 2;
        if n.is_empty() || dots || n.contains(&0) || n.contains(&SLASH) || n.contains(&sep) {
            return Err(invalid(name, "not a single name"));
        }
        if self.is_local() && flavor == Flavor::Windows && n.contains(&COLON) {
            return Err(invalid(name, "a colon in a name"));
        }
        let mut p: Vec<u32> = self.path.chars().collect();
        if p.last() != Some(&sep) {
            p.push(sep);
        }
        if self.is_nested() {
            p.extend(escape(&n));
        } else {
            p.extend(n);
        }
        Ok(Location { scheme: self.scheme.clone(), path: text_of(&p) })
    }

    /// The root this location is under.
    pub fn root(&self) -> Location {
        self.root_as(Flavor::NATIVE)
    }

    fn root_as(&self, flavor: Flavor) -> Location {
        let mut at = self.clone();
        loop {
            if at.is_root_as(flavor) {
                return at;
            }
            match at.parent_as(flavor) {
                Some(up) => at = up,
                None => return at,
            }
        }
    }

    /// What `text`, typed while this location is shown, means: a location
    /// text is taken as it is; `\dir` or `/dir` starts at this location's
    /// root; `C:dir` (Windows) is `C:\dir`; anything else is a path from
    /// here, with `.` and `..`. `..` at a root stays there, except that it
    /// leaves an archive.
    pub fn resolve(&self, text: &Text) -> Result<Location> {
        self.resolve_as(text, Flavor::NATIVE)
    }

    pub fn resolve_as(&self, text: &Text, flavor: Flavor) -> Result<Location> {
        let p: Vec<u32> = text.chars().collect();
        if p.contains(&0) {
            return Err(invalid(text, "a NUL character"));
        }
        if p.is_empty() {
            return Ok(self.clone());
        }
        let windows = flavor == Flavor::Windows;
        let unc = windows && p.len() >= 2 && is_sep(p[0], flavor) && is_sep(p[1], flavor);
        let drive = windows && p.len() >= 2 && is_letter(p[0]) && p[1] == COLON;
        if drive && (p.len() == 2 || !is_sep(p[2], flavor)) {
            // drive-relative: the engine keeps no folder per drive
            let mut abs = vec![p[0], COLON, BACK];
            abs.extend(&p[2..]);
            return Location::parse_as(&text_of(&abs), flavor);
        }
        if unc || drive || (!windows && p[0] == SLASH && self.is_local()) || scheme_end(&p).is_some() {
            return Location::parse_as(text, flavor);
        }
        let local_win = windows && self.is_local();
        let is_part_sep = |c: u32| c == SLASH || (local_win && c == BACK);
        let mut at = if is_part_sep(p[0]) { self.root_as(flavor) } else { self.clone() };
        for part in p.split(|&c| is_part_sep(c)) {
            if part.is_empty() || part == ['.' as u32] {
                continue;
            }
            if part == ['.' as u32, '.' as u32] {
                if let Some(up) = at.parent_as(flavor) {
                    at = up;
                }
                continue;
            }
            at = at.join_as(&text_of(part), flavor)?;
        }
        Ok(at)
    }
}

fn is_sep(c: u32, flavor: Flavor) -> bool {
    c == SLASH || (flavor == Flavor::Windows && c == BACK)
}

/// Does the text start like a local absolute path?
fn is_local_start(p: &[u32], flavor: Flavor) -> bool {
    match flavor {
        Flavor::Unix => p.first() == Some(&SLASH),
        Flavor::Windows => {
            (p.len() >= 2 && is_letter(p[0]) && p[1] == COLON) || p.first().is_some_and(|&c| is_sep(c, flavor))
        }
    }
}

/// The index of the colon that ends a scheme, when the text starts with one.
fn scheme_end(p: &[u32]) -> Option<usize> {
    let colon = p.iter().position(|&c| c == COLON)?;
    let lower = |c: u32| (0x61..=0x7A).contains(&c);
    let digit = |c: u32| (0x30..=0x39).contains(&c);
    if colon >= 2 && lower(p[0]) && p[1..colon].iter().all(|&c| lower(c) || digit(c)) {
        Some(colon)
    } else {
        None
    }
}

/// The index of the border `!` of a nested path: the last `!` of the last
/// run of an odd number of `!` that stands before a `/`.
fn find_border(p: &[u32]) -> Option<usize> {
    let mut found = None;
    let mut i = 0;
    while i < p.len() {
        if p[i] == BANG {
            let start = i;
            while i < p.len() && p[i] == BANG {
                i += 1;
            }
            if (i - start) % 2 == 1 && p.get(i) == Some(&SLASH) {
                found = Some(i - 1);
            }
        } else {
            i += 1;
        }
    }
    found
}

fn escape(p: &[u32]) -> Vec<u32> {
    let mut out = Vec::with_capacity(p.len() + 2);
    for &c in p {
        out.push(c);
        if c == BANG {
            out.push(BANG);
        }
    }
    out
}

/// Undoes `escape`; a single `!` that somebody typed stays one.
fn unescape(p: &[u32]) -> Vec<u32> {
    let mut out = Vec::with_capacity(p.len());
    let mut i = 0;
    while i < p.len() {
        out.push(p[i]);
        if p[i] == BANG && p.get(i + 1) == Some(&BANG) {
            i += 1;
        }
        i += 1;
    }
    out
}

/// A `/` path without empty parts, `.` or `..` (resolved by text), without a
/// slash at either end.
fn clean_slashes(p: &[u32]) -> Vec<u32> {
    let mut parts: Vec<&[u32]> = Vec::new();
    for part in p.split(|&c| c == SLASH) {
        if part.is_empty() || part == ['.' as u32] {
            continue;
        }
        if part == ['.' as u32, '.' as u32] {
            parts.pop();
            continue;
        }
        parts.push(part);
    }
    let mut out = Vec::with_capacity(p.len());
    for (i, part) in parts.iter().enumerate() {
        if i > 0 {
            out.push(SLASH);
        }
        out.extend_from_slice(part);
    }
    out
}

/// The length of the root of a normalised local path: `X:\`, `\\server\share`
/// or `/`.
fn root_len(p: &[u32], flavor: Flavor) -> usize {
    match flavor {
        Flavor::Unix => 1.min(p.len()),
        Flavor::Windows => {
            if p.len() >= 2 && p[0] == BACK && p[1] == BACK {
                // \\server\share
                let mut seps = 0;
                for (i, &c) in p.iter().enumerate().skip(2) {
                    if c == BACK {
                        seps += 1;
                        if seps == 2 {
                            return i;
                        }
                    }
                }
                p.len()
            } else {
                3.min(p.len())
            }
        }
    }
}

/// The one place that brings a local absolute path into the form the engine
/// uses (see the module text). Fails with `invalid-name` for a text that is
/// not an absolute path of that system.
pub fn normalize(text: &Text, flavor: Flavor) -> Result<Text> {
    let p: Vec<u32> = text.chars().collect();
    if p.contains(&0) {
        return Err(invalid(text, "a NUL character"));
    }
    match flavor {
        Flavor::Unix => {
            if p.first() != Some(&SLASH) {
                return Err(invalid(text, "not an absolute path"));
            }
            let mut out = vec![SLASH];
            out.extend(clean_slashes(&p));
            Ok(text_of(&out))
        }
        Flavor::Windows => normalize_windows(text, &p),
    }
}

fn normalize_windows(text: &Text, raw: &[u32]) -> Result<Text> {
    // one kind of separator
    let mut p: Vec<u32> = raw.iter().map(|&c| if c == SLASH { BACK } else { c }).collect();
    let starts = |p: &[u32], s: &str| {
        let s: Vec<u32> = s.chars().map(|c| c as u32).collect();
        p.len() >= s.len()
            && p[..s.len()].iter().zip(&s).all(|(&a, &b)| {
                a == b || (is_letter(a) && is_letter(b) && (a | 0x20) == (b | 0x20))
            })
    };
    // the long-path forms are accepted and written without the prefix
    if starts(&p, "\\\\?\\UNC\\") {
        let mut q = vec![BACK, BACK];
        q.extend(&p[8..]);
        p = q;
    } else if starts(&p, "\\\\?\\") || starts(&p, "\\\\.\\") {
        let rest = &p[4..];
        if rest.len() >= 2 && is_letter(rest[0]) && rest[1] == COLON {
            p = rest.to_vec();
        } else {
            return Err(invalid(text, "a device path"));
        }
    }
    let (mut out, rest): (Vec<u32>, &[u32]) = if p.len() >= 2 && is_letter(p[0]) && p[1] == COLON {
        if p.len() < 3 || p[2] != BACK {
            return Err(invalid(text, "a path relative to a drive"));
        }
        (vec![p[0] & !0x20, COLON, BACK], &p[3..])
    } else if p.len() >= 2 && p[0] == BACK && p[1] == BACK {
        let mut parts = p[2..].split(|&c| c == BACK).filter(|s| !s.is_empty());
        let (Some(server), Some(share)) = (parts.next(), parts.next()) else {
            return Err(invalid(text, "a share needs \\\\server\\share"));
        };
        if server == ['?' as u32] || server == ['.' as u32] {
            // \\?\ and \\.\ are no servers: read again, this would be a device
            return Err(invalid(text, "a device path"));
        }
        if server.contains(&COLON) || share.contains(&COLON) {
            return Err(invalid(text, "a colon in a name"));
        }
        let mut root = vec![BACK, BACK];
        root.extend_from_slice(server);
        root.push(BACK);
        root.extend_from_slice(share);
        let after = after_two_parts(&p[2..]);
        (root, &p[2 + after..])
    } else {
        return Err(invalid(text, "not an absolute path"));
    };
    let unc = out[0] == BACK;
    let mut parts: Vec<&[u32]> = Vec::new();
    for part in rest.split(|&c| c == BACK) {
        if part.is_empty() || part == ['.' as u32] {
            continue;
        }
        if part == ['.' as u32, '.' as u32] {
            parts.pop();
            continue;
        }
        if part.contains(&COLON) {
            // a stream of a file, not a file (see the module text)
            return Err(invalid(text, "a colon in a name"));
        }
        parts.push(part);
    }
    for (i, part) in parts.iter().enumerate() {
        if i > 0 || unc {
            out.push(BACK);
        }
        out.extend_from_slice(part);
    }
    Ok(text_of(&out))
}

/// The length of the first two non-empty `\` parts of `p`, with the
/// separators before and between them.
fn after_two_parts(p: &[u32]) -> usize {
    let mut i = 0;
    for _ in 0..2 {
        while i < p.len() && p[i] == BACK {
            i += 1;
        }
        while i < p.len() && p[i] != BACK {
            i += 1;
        }
    }
    i
}

#[cfg(test)]
mod tests {
    use super::*;
    use Flavor::{Unix, Windows};

    fn t(s: &str) -> Text {
        Text::from(s)
    }

    fn norm(s: &str, f: Flavor) -> String {
        normalize(&t(s), f).unwrap().to_string_lossy()
    }

    fn parse(s: &str, f: Flavor) -> Location {
        Location::parse_as(&t(s), f).unwrap()
    }

    fn text(l: &Location, f: Flavor) -> String {
        l.to_text_as(f).to_string_lossy()
    }

    #[test]
    fn windows_paths_are_normalised() {
        assert_eq!(norm("c:\\", Windows), "C:\\");
        assert_eq!(norm("C:/Users//me/./docs/../x", Windows), "C:\\Users\\me\\x");
        assert_eq!(norm("C:\\dir\\", Windows), "C:\\dir");
        assert_eq!(norm("C:\\..\\..\\a", Windows), "C:\\a");
        // long-path forms lose the prefix
        assert_eq!(norm("\\\\?\\C:\\very\\long", Windows), "C:\\very\\long");
        assert_eq!(norm("\\\\?\\UNC\\srv\\share\\d", Windows), "\\\\srv\\share\\d");
        // shares
        assert_eq!(norm("\\\\srv\\share", Windows), "\\\\srv\\share");
        assert_eq!(norm("//srv/share/", Windows), "\\\\srv\\share");
        assert_eq!(norm("\\\\srv\\share\\a\\..\\b\\", Windows), "\\\\srv\\share\\b");
        // every character of a name stays: trailing dots and spaces too
        assert_eq!(norm("C:\\dir\\name. ", Windows), "C:\\dir\\name. ");
        assert_eq!(norm("C:\\dir\\...\\x", Windows), "C:\\dir\\...\\x");
    }

    #[test]
    fn windows_texts_that_are_no_location() {
        for bad in ["C:", "C:dir", "\\dir", "dir\\x", "\\\\srv", "\\\\srv\\", "\\\\.\\PhysicalDrive0", "\\\\?\\Volume{x}\\", ""] {
            let e = normalize(&t(bad), Windows).unwrap_err();
            assert_eq!(e.code, Code::InvalidName, "{bad}");
        }
        assert!(normalize(&Text::from_code_points([0x43, 0x3A, 0x5C, 0]), Windows).is_err());
    }

    #[test]
    fn unix_paths_are_normalised() {
        assert_eq!(norm("/", Unix), "/");
        assert_eq!(norm("//usr///lib/./x/../y/", Unix), "/usr/lib/y");
        assert_eq!(norm("/../..", Unix), "/");
        assert_eq!(norm("/a\\b/c. ", Unix), "/a\\b/c. ");
        assert!(normalize(&t("usr/lib"), Unix).is_err());
        assert!(normalize(&t("C:\\dir"), Unix).is_err());
    }

    #[test]
    fn local_parent_join_name() {
        let l = parse("C:\\a\\b", Windows);
        assert!(l.is_local());
        assert_eq!(l.name_as(Windows), t("b"));
        let up = l.parent_as(Windows).unwrap();
        assert_eq!(text(&up, Windows), "C:\\a");
        let root = up.parent_as(Windows).unwrap();
        assert_eq!(text(&root, Windows), "C:\\");
        assert!(root.is_root_as(Windows));
        assert!(root.parent_as(Windows).is_none());
        assert_eq!(text(&root.join_as(&t("x y"), Windows).unwrap(), Windows), "C:\\x y");
        assert_eq!(text(&l.join_as(&t("c."), Windows).unwrap(), Windows), "C:\\a\\b\\c.");

        let s = parse("\\\\srv\\share\\d", Windows);
        let sr = s.parent_as(Windows).unwrap();
        assert_eq!(text(&sr, Windows), "\\\\srv\\share");
        assert!(sr.is_root_as(Windows) && sr.parent_as(Windows).is_none());
        assert_eq!(text(&sr.join_as(&t("e"), Windows).unwrap(), Windows), "\\\\srv\\share\\e");

        let u = parse("/usr/lib", Unix);
        assert_eq!(u.name_as(Unix), t("lib"));
        assert_eq!(text(&u.parent_as(Unix).unwrap(), Unix), "/usr");
        let r = parse("/", Unix);
        assert!(r.is_root_as(Unix) && r.parent_as(Unix).is_none());
        assert_eq!(text(&r.join_as(&t("a\\b"), Unix).unwrap(), Unix), "/a\\b");
        for bad in ["", ".", "..", "a/b"] {
            assert!(r.join_as(&t(bad), Unix).is_err(), "{bad}");
        }
        assert!(l.join_as(&t("a\\b"), Windows).is_err());
    }

    #[test]
    fn a_colon_in_a_windows_name_is_refused() {
        // streams: `name:stream`, `name::$DATA`, `dir::$INDEX_ALLOCATION`
        let base = parse("C:\\d", Windows);
        for bad in ["secret.txt:hidden", "secret.txt::$DATA", "dir::$INDEX_ALLOCATION", ":", "a:"] {
            let e = base.join_as(&t(bad), Windows).unwrap_err();
            assert_eq!(e.code, Code::InvalidName, "join {bad}");
            // typed, it is refused or read as something that is no local
            // file ("dir:" may be a scheme); "a:" alone is the drive A
            match base.resolve_as(&t(bad), Windows) {
                Err(e) => assert_eq!(e.code, Code::InvalidName, "resolve {bad}"),
                Ok(l) => assert!(!l.is_local() || bad == "a:", "resolve {bad}: {l:?}"),
            }
            let full = format!("C:\\d\\{bad}");
            assert_eq!(Location::parse_as(&t(&full), Windows).unwrap_err().code, Code::InvalidName, "parse {full}");
            let full = format!("C:\\d\\{bad}\\below");
            assert_eq!(Location::parse_as(&t(&full), Windows).unwrap_err().code, Code::InvalidName, "parse {full}");
        }
        for bad in ["sub\\x.txt:s", "..\\x:y", "\\top:s", "D:\\a:b", "D:a:b", "\\\\srv\\share\\f:s", "\\\\srv\\sh:are\\f"] {
            assert_eq!(base.resolve_as(&t(bad), Windows).unwrap_err().code, Code::InvalidName, "resolve {bad}");
        }
        for bad in ["\\\\?\\C:\\x:y", "\\\\s:1\\share\\f", "zip:C:\\a.zip:s!/m"] {
            assert_eq!(Location::parse_as(&t(bad), Windows).unwrap_err().code, Code::InvalidName, "parse {bad}");
        }
        // even when `..` takes the name away again
        assert!(normalize(&t("C:\\a:b\\..\\c"), Windows).is_err());
        // a member of an archive is no file of Windows: its name may hold one
        let member = parse("zip:C:\\a.zip!/dir", Windows).join_as(&t("12:30.txt"), Windows).unwrap();
        assert_eq!(text(&member, Windows), "zip:C:\\a.zip!/dir/12:30.txt");
        assert_eq!(parse("zip:C:\\a.zip!/dir/12:30.txt", Windows), member);
        // and on Unix it is a character like any other
        let u = parse("/d", Unix);
        assert_eq!(text(&u.join_as(&t("a:b"), Unix).unwrap(), Unix), "/d/a:b");
        assert_eq!(text(&u.resolve_as(&t("x/a::$DATA"), Unix).unwrap(), Unix), "/d/x/a::$DATA");
        assert_eq!(norm("/d/12:30", Unix), "/d/12:30");
    }

    #[test]
    fn parsing_twice_changes_nothing() {
        let nasty = [
            "\\\\?\\UNC\\?\\C:\\Windows",
            "\\\\?\\UNC\\.\\pipe\\x",
            "\\\\?\\UNC\\\\?\\C:\\x",
            "\\\\?\\UNC\\srv\\share\\a",
            "\\\\?\\UNC\\\\srv\\\\share\\\\a\\",
            "\\\\?\\unc\\UNC\\share",
            "\\\\?\\UNC\\UNC\\?\\C:",
            "\\\\?\\C:\\x\\..\\y",
            "\\\\?\\c:/x",
            "\\\\.\\C:\\x",
            "\\\\.\\pipe\\x",
            "\\\\?\\\\?\\C:\\x",
            "\\\\?\\?\\C:\\x",
            "\\\\?\\Volume{1234}\\x",
            "\\\\.\\.\\x\\y",
            "\\\\?\\.\\x\\y",
            "\\\\..\\x\\y",
            "\\\\...\\x\\y",
            "\\\\??\\x\\y",
            "//?/UNC/?/C:/x",
            "//srv/share/../..",
            "\\\\srv\\share\\..\\..\\..",
            "\\\\srv\\\\\\share",
            "c:/a/./b/../c/",
            "C:\\..\\..",
            "C:\\a. \\b ",
            "C:\\\\?\\UNC\\x",
            "C:\\con",
            "zip:C:\\a.zip!/x/../y",
            "zip:\\\\?\\UNC\\srv\\share\\a.zip!/m",
            "zip:zip:c:/a.zip!!/b.zip!/c",
            "sftp:site//a/../b/",
            "sftp:site",
            "tmp:1",
            "file:C:\\x",
            "/a//b/../c/",
            "/",
            "//",
        ];
        for flavor in [Windows, Unix] {
            for raw in nasty {
                let Ok(once) = Location::parse_as(&t(raw), flavor) else {
                    continue;
                };
                let shown = once.to_text_as(flavor);
                let twice = Location::parse_as(&shown, flavor);
                assert_eq!(twice.as_ref().ok(), Some(&once), "{raw} -> {shown} -> {twice:?} ({flavor:?})");
                assert_eq!(twice.unwrap().to_text_as(flavor), shown, "{raw} ({flavor:?})");
            }
        }
        // what the review found: neither may come out as another kind of path
        for bad in ["\\\\?\\UNC\\?\\C:\\Windows", "\\\\?\\UNC\\.\\pipe\\x", "\\\\?\\x\\y", "\\\\.\\x\\y"] {
            assert_eq!(Location::parse_as(&t(bad), Windows).unwrap_err().code, Code::InvalidName, "{bad}");
        }
        assert_eq!(norm("\\\\?\\UNC\\srv\\share\\a", Windows), "\\\\srv\\share\\a");
    }

    #[test]
    fn the_name_of_a_site() {
        for good in ["scp:site/x", "ftp:site/x", "sftp:site", "sftp:me@host.example/x", "sftp:a-b_c.1/", "sftp:9"] {
            assert!(Location::parse_as(&t(good), Unix).is_ok(), "{good}");
        }
        for bad in [
            "sftp:-oProxyCommand=calc/x",
            "sftp:-v",
            "scp:-v/x",
            "ftp:-v/x",
            "scp:a b/x",
            "sftp:-",
            "sftp:a b/x",
            "sftp:a=b/x",
            "sftp:a:b/x",
            "sftp:a\\b/x",
            "sftp:a;b",
            "sftp:a$(x)",
            "sftp:a\nb",
            "sftp:h\u{f6}st/x",
            "sftp:/x",
            "sftp:",
        ] {
            assert_eq!(Location::parse_as(&t(bad), Unix).unwrap_err().code, Code::InvalidName, "{bad}");
            assert_eq!(Location::parse_as(&t(bad), Windows).unwrap_err().code, Code::InvalidName, "{bad}");
        }
        // inside another location too
        assert!(Location::parse_as(&t("zip:sftp:-x/a.zip!/m"), Unix).is_err());
        assert!(parse("/d", Unix).resolve_as(&t("sftp:-x/a"), Unix).is_err());
    }

    #[test]
    fn names_that_are_not_unicode_survive_the_text_form() {
        let mut name = Text::from("bad");
        name.push_code_point(0xDCFF);
        name.push_str(".txt");
        let l = parse("/tmp", Unix).join_as(&name, Unix).unwrap();
        let again = Location::parse_as(&l.to_text_as(Unix), Unix).unwrap();
        assert_eq!(again, l);
        assert_eq!(again.name_as(Unix), name);

        let mut name = Text::from("w");
        name.push_code_point(0xD800);
        let l = parse("C:\\d", Windows).join_as(&name, Windows).unwrap();
        let again = Location::parse_as(&l.to_text_as(Windows), Windows).unwrap();
        assert_eq!(again.name_as(Windows), name);
    }

    #[test]
    fn schemes() {
        let l = parse("tmp:1", Unix);
        assert_eq!((l.scheme.as_str(), l.path.to_string_lossy().as_str()), ("tmp", "1"));
        assert!(l.is_root_as(Unix) && l.parent_as(Unix).is_none());
        assert_eq!(text(&l, Unix), "tmp:1");

        let l = parse("sftp:site/dir//sub/", Unix);
        assert_eq!(text(&l, Unix), "sftp:site/dir/sub");
        assert_eq!(l.flat_parts().unwrap(), (t("site"), t("/dir/sub")));
        assert_eq!(l.name_as(Unix), t("sub"));
        let up = l.parent_as(Unix).unwrap().parent_as(Unix).unwrap();
        assert_eq!(text(&up, Unix), "sftp:site/");
        assert!(up.is_root_as(Unix) && up.parent_as(Unix).is_none());
        assert_eq!(text(&up.join_as(&t("etc"), Unix).unwrap(), Unix), "sftp:site/etc");
        let home = parse("sftp:site", Unix);
        assert!(home.is_root_as(Unix));
        assert_eq!(home.flat_parts().unwrap(), (t("site"), t("")));

        // a drive letter is no scheme, and a scheme is no drive
        assert!(parse("c:\\x", Windows).is_local());
        assert!(Location::parse_as(&t("c:\\x"), Unix).is_err());
        assert!(Location::parse_as(&t("nosuch"), Unix).is_err());
        assert!(Location::parse_as(&t("zip:/a.zip"), Unix).is_err());
        assert!(Location::parse_as(&t("sftp:"), Unix).is_err());
    }

    #[test]
    fn archives_nest() {
        let l = parse("zip:C:\\a.zip!/dir/x.txt", Windows);
        assert_eq!(l.scheme, "zip");
        let (outer, inner) = l.nested_parts_as(Windows).unwrap();
        assert_eq!(text(&outer, Windows), "C:\\a.zip");
        assert_eq!(inner, t("dir/x.txt"));
        assert_eq!(l.name_as(Windows), t("x.txt"));
        let dir = l.parent_as(Windows).unwrap();
        assert_eq!(text(&dir, Windows), "zip:C:\\a.zip!/dir");
        let root = dir.parent_as(Windows).unwrap();
        assert_eq!(text(&root, Windows), "zip:C:\\a.zip!/");
        assert!(root.is_root_as(Windows));
        // leaving the archive: the folder the file is in
        assert_eq!(text(&root.parent_as(Windows).unwrap(), Windows), "C:\\");
        assert_eq!(text(&root.join_as(&t("n"), Windows).unwrap(), Windows), "zip:C:\\a.zip!/n");

        // an archive in an archive, on a remote site
        let inner_zip = parse("zip:sftp:site/a.zip!/b.zip", Unix);
        let deep = Location::nested_as("zip", &inner_zip, &t("c/d"), Unix);
        assert_eq!(text(&deep, Unix), "zip:zip:sftp:site/a.zip!!/b.zip!/c/d");
        let again = parse(&text(&deep, Unix), Unix);
        assert_eq!(again, deep);
        let (o, i) = again.nested_parts_as(Unix).unwrap();
        assert_eq!(o, inner_zip);
        assert_eq!(i, t("c/d"));
    }

    #[test]
    fn a_bang_in_a_name_is_doubled() {
        // an archive file called "odd!" in a folder "x!", a member "m!/n!"
        let outer = parse("/x!/odd!", Unix);
        let l = Location::nested_as("zip", &outer, &t("m!/n!"), Unix);
        assert_eq!(text(&l, Unix), "zip:/x!!/odd!!!/m!!/n!!");
        let again = parse(&text(&l, Unix), Unix);
        assert_eq!(again, l);
        let (o, i) = again.nested_parts_as(Unix).unwrap();
        assert_eq!(text(&o, Unix), "/x!/odd!");
        assert_eq!(i, t("m!/n!"));
        assert_eq!(again.name_as(Unix), t("n!"));
        let up = again.parent_as(Unix).unwrap();
        assert_eq!(up.name_as(Unix), t("m!"));
        assert_eq!(up.join_as(&t("n!"), Unix).unwrap(), l);
    }

    #[test]
    fn typed_text_resolves_against_a_base() {
        let base = parse("C:\\Users\\me", Windows);
        let r = |s: &str| text(&base.resolve_as(&t(s), Windows).unwrap(), Windows);
        assert_eq!(r("docs"), "C:\\Users\\me\\docs");
        assert_eq!(r("..\\..\\x/y"), "C:\\x\\y");
        assert_eq!(r("..\\..\\..\\.."), "C:\\");
        assert_eq!(r("\\Windows"), "C:\\Windows");
        assert_eq!(r("/Windows/"), "C:\\Windows");
        assert_eq!(r("D:\\other"), "D:\\other");
        assert_eq!(r("d:other"), "D:\\other");
        assert_eq!(r("D:"), "D:\\");
        assert_eq!(r("\\\\srv\\share\\d"), "\\\\srv\\share\\d");
        assert_eq!(r("zip:C:\\a.zip!/d"), "zip:C:\\a.zip!/d");
        assert_eq!(r(""), "C:\\Users\\me");
        assert_eq!(r("."), "C:\\Users\\me");
        assert_eq!(r("name. "), "C:\\Users\\me\\name. ");

        let base = parse("/home/me", Unix);
        let r = |s: &str| text(&base.resolve_as(&t(s), Unix).unwrap(), Unix);
        assert_eq!(r("a/../b"), "/home/me/b");
        assert_eq!(r("/etc"), "/etc");
        assert_eq!(r("../../.."), "/");
        assert_eq!(r("sftp:site/x"), "sftp:site/x");

        let base = parse("zip:/a.zip!/dir", Unix);
        let r = |s: &str| text(&base.resolve_as(&t(s), Unix).unwrap(), Unix);
        assert_eq!(r("sub"), "zip:/a.zip!/dir/sub");
        assert_eq!(r("/top"), "zip:/a.zip!/top");
        assert_eq!(r(".."), "zip:/a.zip!/");
        assert_eq!(r("../.."), "/");
        let base = parse("sftp:site/var/log", Unix);
        let r = |s: &str| text(&base.resolve_as(&t(s), Unix).unwrap(), Unix);
        assert_eq!(r("/etc"), "sftp:site/etc");
        assert_eq!(r("../x"), "sftp:site/var/x");
    }
}

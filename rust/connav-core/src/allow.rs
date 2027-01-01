//! `Allowed`: the links that a caller may be led away by.
//!
//! The text of a link is data: whoever made the link chose it. When it
//! leads away from this machine, the attempt to follow it tells a server who
//! the user is. So the engine goes through such a link only when the caller
//! passed that link with that text for this call, and it compares both at
//! the moment the link is passed: the text is read from the handle of the
//! link that was arrived at, it is compared, and the walk goes on by that
//! same text (`local/follow.rs`, `local/follow_unix.rs`). A link that was
//! made anew with another text since the user said yes is another link, and
//! so is a link further on that nobody was asked about.
//!
//! There is no "every link". A place a user names by its own path
//! (`\\server\share\x`, a folder in a network mount) is no link and needs no
//! pair.
//!
//! A pair is the location of the link and its text, both as the error
//! `network-link` names them (`Error::path`, `Error::link`). The location is
//! compared as names of this machine are: on Windows without regard to case
//! and after the path was normalised, elsewhere as it is after it was
//! normalised. The text is compared unit for unit.

use std::sync::Arc;

use crate::location::Location;
use crate::text::Text;

/// The links that may be passed (see the module text). A clone shares the
/// pairs.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Allowed {
    /// The location as `key` gives it, and the text.
    pairs: Option<Arc<[(Text, Text)]>>,
}

/// How the location of a link is compared.
fn key(link: &Text) -> Text {
    // (a path without a form a location has, `\\?\Volume{..}\x`, is
    // compared as it is written)
    let plain = Location::parse(link).ok().filter(Location::is_local).map_or_else(|| link.clone(), |l| l.path);
    if cfg!(windows) {
        plain.lower()
    } else {
        plain
    }
}

impl Allowed {
    /// No link that leads away is passed.
    pub const fn none() -> Allowed {
        Allowed { pairs: None }
    }

    /// The pairs of a link's location and its text.
    pub fn new(pairs: impl IntoIterator<Item = (Text, Text)>) -> Allowed {
        let pairs: Vec<(Text, Text)> = pairs.into_iter().map(|(link, text)| (key(&link), text)).collect();
        Allowed { pairs: (!pairs.is_empty()).then(|| pairs.into()) }
    }

    pub fn is_empty(&self) -> bool {
        self.pairs.is_none()
    }

    /// The pairs, the locations in the form they are compared in.
    pub fn pairs(&self) -> Vec<(Text, Text)> {
        self.pairs.as_deref().map(<[_]>::to_vec).unwrap_or_default()
    }

    /// May the link at `link` be passed that holds `text` now?
    pub fn lets(&self, link: &Text, text: &Text) -> bool {
        let Some(pairs) = &self.pairs else { return false };
        // the text first: it is compared without any work
        let mut same = pairs.iter().filter(|(_, t)| t == text).peekable();
        if same.peek().is_none() {
            return false;
        }
        let link = key(link);
        same.any(|(l, _)| *l == link)
    }

    /// Is one of the links on the way to `loc`, or `loc` itself? By the names.
    pub(crate) fn is_passed_to(&self, loc: &Location) -> bool {
        let Some(pairs) = &self.pairs else { return false };
        let mut at = Some(loc.clone());
        while let Some(place) = at {
            let link = key(&place.to_text());
            if pairs.iter().any(|(l, _)| *l == link) {
                return true;
            }
            at = place.parent();
        }
        false
    }

    /// These pairs and those of `other`.
    pub fn and(&self, other: &Allowed) -> Allowed {
        match (&self.pairs, &other.pairs) {
            (_, None) => self.clone(),
            (None, _) => other.clone(),
            (Some(a), Some(b)) if Arc::ptr_eq(a, b) => self.clone(),
            (Some(a), Some(b)) => {
                let new = b.iter().filter(|pair| !a.contains(pair));
                Allowed { pairs: Some(a.iter().chain(new).cloned().collect()) }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(s: &str) -> Text {
        Text::from(s)
    }

    #[test]
    fn a_pair_is_a_place_and_a_text() {
        let (a, b) = if cfg!(windows) { ("C:\\d\\Link", "C:\\d\\other") } else { ("/d/Link", "/d/other") };
        let yes = Allowed::new([(text(a), text("T1")), (text(b), text("t2"))]);
        assert!(yes.lets(&text(a), &text("T1")) && yes.lets(&text(b), &text("t2")));
        // the text of another pair, another text, the same in another case
        assert!(!yes.lets(&text(a), &text("t2")) && !yes.lets(&text(a), &text("T")) && !yes.lets(&text(a), &text("t1")));
        // the place by the rule for names of this machine
        assert_eq!(yes.lets(&text(&a.to_lowercase()), &text("T1")), cfg!(windows));
        if cfg!(windows) {
            assert!(yes.lets(&text("\\\\?\\c:\\D\\.\\link"), &text("T1")) && yes.lets(&text("C:/d/Link"), &text("T1")));
            // a path that is no location is compared as it is written
            let volume = "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\l";
            assert!(Allowed::new([(text(volume), text("T"))]).lets(&text(volume), &text("T")));
        }
        assert!(!yes.lets(&text(&format!("{a}s")), &text("T1")) && !yes.lets(&text(""), &text("T1")));
        assert!(Allowed::none().is_empty() && Allowed::new([]).is_empty() && !Allowed::none().lets(&text(a), &text("T1")));
    }

    #[test]
    fn the_pairs_of_two() {
        let (a, b) = if cfg!(windows) { ("C:\\a", "C:\\b") } else { ("/a", "/b") };
        let (one, two) = (Allowed::new([(text(a), text("1"))]), Allowed::new([(text(b), text("2")), (text(a), text("1"))]));
        let both = one.and(&two);
        assert!(both.lets(&text(a), &text("1")) && both.lets(&text(b), &text("2")) && !both.lets(&text(a), &text("2")));
        assert_eq!(both.pairs.as_ref().map(|p| p.len()), Some(2));
        assert_eq!((one.and(&Allowed::none()), Allowed::none().and(&one)), (one.clone(), one));
    }
}

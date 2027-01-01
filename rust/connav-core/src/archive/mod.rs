//! Archives as folders: zip and tar.
//!
//! Location. An archive is a place like a folder, with the text
//!
//! ```text
//! zip:<location of the file>!/<member path>
//! tar:<location of the file>!/<member path>
//! ```
//!
//! for example `zip:C:\work\a.zip!/src/main.c` or `tar:/home/u/b.tar.gz!/`.
//! `<member path>` has `/` between the names and is empty for the archive
//! itself; every `!` in either part is doubled (`location.rs`, "nested
//! schemes"). `tar` is every tar, plain or packed. The folder above the
//! archive's own is the one the file is in, so a panel goes into an archive
//! by the location `<scheme>:<file>!/` and leaves it with `parent`. The
//! file can be a member of another archive: such an archive is read into
//! memory (`MAX_NESTED`, counted over all levels) and cannot be changed.
//!
//! What is read: zip with stored and deflated members, also zip64; tar in
//! the old, the ustar, the pax and the GNU form, plain or packed with gzip,
//! bzip2 or xz. What is changed: zip (members added, replaced, renamed and
//! removed). What is made (job `pack`): zip, tar, tar.gz. An encrypted
//! member and one packed in another way are shown and not read.
//!
//! Modules: `names` (what a member name may be), `source` (bytes and
//! packing), `index` (the tree), `zip` and `tar` (the formats, reading),
//! `live` (open archives, the provider), `write` (the formats, writing),
//! `edit` (changes), `time`.
//!
//! An archive is data of whoever made it. What that means here:
//!
//! * a member name becomes a place only through `names::parts`. A member
//!   with an absolute name, a `..`, a drive letter, a `\\server` or a NUL,
//!   and one that wants to be below a file or a link, is not in the tree:
//!   nothing can copy it. It is counted and named in `ArchiveFacts`;
//! * every place and length is compared with the length of the file before
//!   it is used, and memory is taken for what was read, not for what a
//!   number says. The limits are the constants below; a member never gives
//!   more bytes than it says it has, and one whose bytes are fewer, or have
//!   another check sum, is an error before the file it is copied to has
//!   its name;
//! * what is kept of an archive has a bound in bytes, not only in members
//!   (`MAX_TEXT`), and so has what stays when nobody uses it any more
//!   (`live`, `KEPT_BYTES`);
//! * unpacking ends when the caller's `Control` says so, whatever the bytes
//!   are (`source`);
//! * the text of a link is text. It is followed inside the tree here and
//!   nowhere else. A copy makes the link only when it stays inside the
//!   folder that is copied into (`names::stays_inside`, `ops.rs`);
//! * of a mode only the nine permission bits are taken, an owner is shown
//!   and never set, a pipe or a device is shown and never made.
//!
//! Mark of the web. A file on a Windows disk that came from the internet has
//! a stream `Zone.Identifier` that says so, and Windows asks before it runs
//! such a file. When the outermost archive has one, every file that is
//! unpacked from it, on any level, gets the same (`Reader::origin`,
//! `WriteOptions::zone`), and a zip that is changed keeps its own. It is
//! read through the handle the bytes come from, each time the archive is
//! opened, and never kept with the tree. One that cannot be read counts as
//! there, and one that cannot be written is said (`provider::NO_MARK`). On a
//! file system without streams, and on every other system, there is nothing
//! to carry and nothing is said.
//!
//! Changes. A zip is written anew beside the old one, with the members that
//! stay copied as they are, and takes its name when it is complete
//! (`edit`): until then, and after every error and cancel, the old one is
//! as it was. A job makes all its changes to an archive in one such step.

mod edit;
mod index;
mod live;
pub(crate) mod names;
mod source;
mod tar;
#[cfg(test)]
pub(crate) mod bounds;
#[cfg(test)]
pub(crate) mod tests;
pub(crate) mod time;
mod write;
mod zip;

use std::sync::Arc;

use crate::engine::Shared;
use crate::allow::Allowed;
use crate::error::Result;
use crate::location::Location;
use crate::provider::Control;
use crate::text::Text;

pub use edit::{pack, LEVEL};

/// Members of one archive; one with more is not opened (`limit`).
pub const MAX_MEMBERS: u64 = 500_000;
/// Members and the folders their names make.
pub const MAX_NODES: usize = 1_000_000;
/// Bytes of the directory of a zip.
pub const MAX_DIRECTORY: u64 = 256 << 20;
/// Bytes of a member name, and folders in it.
pub const MAX_NAME: usize = 4096;
pub const MAX_DEPTH: u32 = 200;
/// Bytes of a head with a long name or pax records.
pub const MAX_META: u64 = 1 << 20;
/// Bytes of the text of a link.
pub const MAX_LINK: u64 = 4096;
/// Bytes of the name of an owner or a group; a longer one is dropped, and
/// the member stays.
pub const MAX_OWNER: usize = 256;
/// Bytes of all names, link texts, owners, extra fields and comments of one
/// archive together; one with more is not opened (`limit`).
pub const MAX_TEXT: u64 = 128 << 20;
/// Links followed for one name.
pub const MAX_LINKS: u32 = 40;
/// Bytes of an archive that is a member of another one, together with those
/// it is in that are members themselves, and how many archives may be inside
/// each other.
pub const MAX_NESTED: u64 = 256 << 20;
pub const MAX_LEVELS: usize = 4;
/// Bytes of the dictionary of an xz file (`xz -9` uses as much).
pub const MAX_DICTIONARY: u64 = 64 << 20;
/// Bytes one job takes out of archives, unless its option `max_unpacked`
/// says otherwise.
pub const MAX_UNPACKED: u64 = 1 << 40;
/// A job asks before it unpacks more than `RATIO` times the bytes the
/// members take in the archive, when that is more than `RATIO_FROM` bytes.
pub const RATIO: u64 = 100;
pub const RATIO_FROM: u64 = 64 << 20;

/// The codes this module adds to `error::Code` (as `Code::Other`).
pub const NOT_AN_ARCHIVE: &str = "not-an-archive";
/// The member is encrypted.
pub const ENCRYPTED: &str = "encrypted";
/// The member, or the whole file, is packed in a way that is not read here.
pub const PACKING_METHOD: &str = "packing-method";
/// This archive cannot be changed.
pub const ARCHIVE_FIXED: &str = "archive-fixed";
pub use names::{NAME_CLASH, UNSAFE_NAME};

/// A format: its name, the scheme of its locations, the ends of its file
/// names, and whether it is read, made and changed here.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Format {
    pub name: &'static str,
    pub scheme: &'static str,
    pub ends: &'static [&'static str],
    pub reads: bool,
    pub makes: bool,
    pub changes: bool,
}

/// Every format that is recognised. The first end is the one a new archive
/// gets. The files of other programs that are zip files (an office
/// document, a Java archive) are recognised by `probe`, not by name.
pub const FORMATS: &[Format] = &[
    Format { name: "zip", scheme: "zip", ends: &[".zip", ".jar", ".whl", ".apk", ".epub"], reads: true, makes: true, changes: true },
    Format { name: "tar.gz", scheme: "tar", ends: &[".tar.gz", ".tgz"], reads: true, makes: true, changes: false },
    Format { name: "tar.bz2", scheme: "tar", ends: &[".tar.bz2", ".tbz2", ".tbz"], reads: true, makes: false, changes: false },
    Format { name: "tar.xz", scheme: "tar", ends: &[".tar.xz", ".txz"], reads: true, makes: false, changes: false },
    Format { name: "tar", scheme: "tar", ends: &[".tar"], reads: true, makes: true, changes: false },
];

/// The format a file name stands for. Looks at the name only.
pub fn by_name(name: &Text) -> Option<&'static Format> {
    let name = name.lower();
    let ends = |end: &&&str| name.len() > end.len() && name.as_bytes().ends_with(end.as_bytes());
    FORMATS.iter().find(|f| f.ends.iter().any(|e| ends(&e)))
}

pub fn by_format(name: &str) -> Option<&'static Format> {
    FORMATS.iter().find(|f| f.name == name)
}

/// The location inside the archive `file`.
pub fn enter(file: &Location, format: &Format) -> Location {
    Location::nested(format.scheme, file, &Text::new())
}

/// What the file is, by its first bytes: None when it is no archive.
/// Waits for the file. A packed file that cannot be unpacked at its start is
/// no archive; one that needs too much memory, or is packed with a feature
/// the decoder does not have, is an error (`limit`, `packing-method`): what
/// is in it is not known. `away`: the links that lead away and may be passed on
/// the way to it (`allow.rs`).
pub fn probe(shared: &Arc<Shared>, file: &Location, away: &Allowed, ctl: &Control) -> Result<Option<&'static Format>> {
    live::probe(shared, file, away, ctl)
}

/// Registers the two providers with the engine.
pub fn install(shared: &Arc<Shared>) {
    for scheme in crate::location::NESTED {
        shared.register(Arc::new(live::ArchiveProvider::new(shared, scheme)));
    }
}

//! The fonts text is drawn with: those in the font folders of the system.
//!
//! They are read once in a process, when the first picture that has text asks
//! for a font. A picture names families, never a file: nothing it says is a
//! path here. The list of folders is short and fixed (`folders`), neither they
//! nor anything in them is followed where it is a link, so no font is looked for
//! on another machine.
//!
//! A font can hold SVG pictures of its letters. `usvg` reads those with its own
//! defaults, which open the files they name, and there is no option against it.
//! So it never sees them: each font is given to it without that table.

use std::io::Read;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

use resvg::usvg::fontdb::{Database, Family, Query, Source};
use resvg::usvg::{Font, FontData, FontKey, FontResolver, FontdbResolver};

use crate::Clock;

/// Font files read at most, entries of folders looked at, how deep the folders
/// are walked, and the time all of it may take. What is past one of these is as
/// if it were not there, for as long as the process runs.
const MAX_FILES: usize = 8192;
const MAX_ENTRIES: usize = 50_000;
const MAX_READ_TIME: Duration = Duration::from_secs(10);
const MAX_FOLDERS: usize = 1024;
const MAX_NESTING: usize = 6;
/// Different fonts one picture may use, and their bytes in all: a font is
/// copied into memory for the picture that uses it.
pub const MAX_FONTS: usize = 32;
pub const MAX_FONT_BYTES: usize = 192 << 20;
/// Searches through all fonts for a character the chosen one does not have.
pub const MAX_FALLBACKS: usize = 200;

/// The folders of the system with fonts, for every user of the machine.
///
/// `\SystemRoot` is the name the kernel itself has for the folder Windows was
/// started from, always on a disk of this machine. An environment variable or a
/// drive letter could stand for a place on another one.
#[cfg(windows)]
fn folders() -> Vec<PathBuf> {
    vec![r"\\?\GLOBALROOT\SystemRoot\Fonts".into()]
}

#[cfg(target_os = "macos")]
fn folders() -> Vec<PathBuf> {
    vec!["/System/Library/Fonts".into(), "/Library/Fonts".into()]
}

#[cfg(not(any(windows, target_os = "macos")))]
fn folders() -> Vec<PathBuf> {
    vec!["/usr/share/fonts".into(), "/usr/local/share/fonts".into()]
}

/// The font files below `roots`. A link is not followed, whatever it leads to,
/// and a root that is one is left out.
fn files(roots: Vec<PathBuf>, end: Instant) -> Vec<PathBuf> {
    let mut found = Vec::new();
    let plain = |p: &PathBuf| std::fs::symlink_metadata(p).is_ok_and(|m| m.is_dir());
    let mut left: Vec<(PathBuf, usize)> = roots.into_iter().filter(plain).map(|p| (p, 0)).collect();
    let (mut folders, mut seen) = (0, 0);
    while let Some((folder, depth)) = left.pop() {
        folders += 1;
        if folders > MAX_FOLDERS || seen > MAX_ENTRIES {
            break;
        }
        let Ok(entries) = std::fs::read_dir(&folder) else { continue };
        for entry in entries {
            seen += 1;
            if seen > MAX_ENTRIES || (seen % 64 == 0 && Instant::now() >= end) {
                left.clear();
                break;
            }
            // the kind of the entry itself, not of what a link leads to
            let Ok(entry) = entry else { continue };
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_dir() && depth < MAX_NESTING {
                left.push((entry.path(), depth + 1));
            } else if kind.is_file() && is_font(&entry.path()) && found.len() < MAX_FILES {
                found.push(entry.path());
            }
        }
    }
    found.sort();
    found
}

fn is_font(path: &Path) -> bool {
    path.extension()
        .and_then(|e| e.to_str())
        .is_some_and(|e| ["ttf", "ttc", "otf", "otc"].contains(&e.to_ascii_lowercase().as_str()))
}

/// The first of `names` that is there.
fn first(db: &Database, names: &[&str]) -> Option<String> {
    names
        .iter()
        .find(|name| db.query(&Query { families: &[Family::Name(name)], ..Query::default() }).is_some())
        .map(|name| name.to_string())
}

fn read(roots: Vec<PathBuf>, end: Instant) -> Database {
    let mut db = Database::new();
    for file in files(roots, end) {
        if Instant::now() >= end {
            break;
        }
        // one file that no reader is ready for does not take the others away
        let _ = catch_unwind(AssertUnwindSafe(|| db.load_font_file(file)));
    }
    // What the general families are here. Text whose family is not there falls
    // back to "serif", so that one has to be some font of this machine.
    let any = db.faces().next().and_then(|f| f.families.first()).map(|f| f.0.clone());
    let sans = first(&db, &["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Noto Sans", "Ubuntu"]).or(any);
    let serif = first(&db, &["Times New Roman", "Times", "Liberation Serif", "DejaVu Serif", "Noto Serif"]).or(sans.clone());
    let mono = first(&db, &["Courier New", "Courier", "Liberation Mono", "DejaVu Sans Mono", "Noto Sans Mono"]).or(sans.clone());
    let cursive = first(&db, &["Comic Sans MS", "Apple Chancery"]).or(sans.clone());
    let fantasy = first(&db, &["Impact", "Papyrus"]).or(sans.clone());
    if let (Some(sans), Some(serif), Some(mono), Some(cursive), Some(fantasy)) = (sans, serif, mono, cursive, fantasy) {
        db.set_sans_serif_family(sans);
        db.set_serif_family(serif);
        db.set_monospace_family(mono);
        db.set_cursive_family(cursive);
        db.set_fantasy_family(fantasy);
    }
    db
}

/// How often the font folders were read in this process: 0 or 1.
pub static READS: AtomicUsize = AtomicUsize::new(0);

/// Every font there is, and what finds one of them by its name.
struct All {
    db: Arc<Database>,
    finder: FontdbResolver,
}

impl All {
    fn read(roots: Vec<PathBuf>) -> All {
        let db = Arc::new(read(roots, Instant::now() + MAX_READ_TIME));
        let same = db.clone();
        All { db, finder: FontdbResolver::new(move || same) }
    }

    /// The file and the number of a font: a key counts them in their order.
    fn file(&self, key: FontKey) -> Option<(&Path, u32)> {
        let face = self.db.faces().nth(usize::try_from(key.0).ok()?)?;
        match &face.source {
            Source::File(path) | Source::SharedFile(path, _) => Some((path, face.index)),
            Source::Binary(_) => None,
        }
    }
}

static SYSTEM: LazyLock<All> = LazyLock::new(|| {
    READS.fetch_add(1, Ordering::Relaxed);
    All::read(folders())
});

/// Take the table of SVG pictures out of font number `index` of a file: its
/// name in the list of tables becomes one that nothing looks for.
fn without_pictures(data: &mut [u8], index: u32) {
    let number = |data: &[u8], at: usize, size: usize| {
        data.get(at..at + size).map(|b| b.iter().fold(0usize, |n, b| n << 8 | *b as usize))
    };
    let start = if data.starts_with(b"ttcf") { number(data, 12 + 4 * index as usize, 4) } else { Some(0) };
    let Some((start, tables)) = start.and_then(|s| Some((s, number(data, s + 4, 2)?))) else { return };
    for n in 0..tables {
        let at = start + 12 + 16 * n;
        match data.get_mut(at..at + 4) {
            Some(tag) if tag == b"SVG " => tag.copy_from_slice(b"SVG!"),
            Some(_) => {}
            None => return,
        }
    }
}

/// The fonts for one picture: those of the system within the bounds above.
pub struct Fonts<'a> {
    clock: &'a Clock,
    /// A test's own fonts in the place of those of the system.
    own: Option<All>,
    fonts: AtomicUsize,
    bytes: AtomicUsize,
    fallbacks: AtomicUsize,
    /// Some text has no font and is not drawn.
    pub missing: AtomicBool,
}

impl<'a> Fonts<'a> {
    pub fn new(clock: &'a Clock) -> Self {
        Fonts {
            clock,
            own: None,
            fonts: AtomicUsize::new(0),
            bytes: AtomicUsize::new(0),
            fallbacks: AtomicUsize::new(0),
            missing: AtomicBool::new(false),
        }
    }

    /// With the fonts below these folders only.
    #[cfg(test)]
    pub fn of(clock: &'a Clock, roots: Vec<PathBuf>) -> Self {
        Fonts { own: Some(All::read(roots)), ..Self::new(clock) }
    }

    fn all(&self) -> &All {
        self.own.as_ref().unwrap_or(&SYSTEM)
    }

    /// The font, where it is within what this picture may still use.
    fn within(&self, key: FontKey) -> Option<FontData> {
        if self.clock.over() || self.fonts.fetch_add(1, Ordering::Relaxed) >= MAX_FONTS {
            return None;
        }
        let (file, index) = self.all().file(key)?;
        // counted before it is read
        let size = usize::try_from(std::fs::metadata(file).ok()?.len()).ok()?;
        if self.bytes.fetch_add(size, Ordering::Relaxed).saturating_add(size) > MAX_FONT_BYTES {
            return None;
        }
        let mut data = Vec::with_capacity(size);
        std::fs::File::open(file).ok()?.take(size as u64).read_to_end(&mut data).ok()?;
        without_pictures(&mut data, index);
        Some(FontData::new(data, index))
    }
}

impl FontResolver for Fonts<'_> {
    fn select_font(&self, font: &Font) -> Option<FontKey> {
        let found = if self.clock.over() { None } else { self.all().finder.select_font(font) };
        if found.is_none() {
            self.missing.store(true, Ordering::Relaxed);
        }
        found
    }

    fn select_fallback(&self, c: char, font: &Font, used: &[FontKey]) -> Option<FontKey> {
        // each of these opens one font after the other
        if self.clock.over() || self.fallbacks.fetch_add(1, Ordering::Relaxed) >= MAX_FALLBACKS {
            return None;
        }
        self.all().finder.select_fallback(c, font, used)
    }

    fn load(&self, key: FontKey) -> Option<FontData> {
        let data = self.within(key);
        if data.is_none() {
            self.missing.store(true, Ordering::Relaxed);
        }
        data
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn soon() -> Instant {
        Instant::now() + MAX_READ_TIME
    }

    #[test]
    fn the_folders_are_places_of_this_machine() {
        for folder in folders() {
            assert!(folder.is_absolute());
            if cfg!(windows) {
                assert_eq!(folder.to_str().unwrap(), r"\\?\GLOBALROOT\SystemRoot\Fonts");
                assert!(!files(vec![folder], soon()).is_empty(), "the fonts of Windows");
            }
        }
    }

    #[test]
    fn a_folder_that_is_a_link_is_no_place_for_fonts() {
        let root = std::env::temp_dir().join(format!("conui-svg-link-{}", std::process::id()));
        std::fs::create_dir_all(root.join("real")).unwrap();
        std::fs::write(root.join("real/one.ttf"), b"no font").unwrap();
        #[cfg(windows)]
        let made = std::os::windows::fs::symlink_dir(root.join("real"), root.join("link"));
        #[cfg(not(windows))]
        let made = std::os::unix::fs::symlink(root.join("real"), root.join("link"));
        assert_eq!(files(vec![root.join("real")], soon()).len(), 1);
        // a user of Windows may not be allowed to make one
        if made.is_ok() {
            assert!(files(vec![root.join("link")], soon()).is_empty());
            assert_eq!(files(vec![root.clone()], soon()).len(), 1);
        }
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn reading_ends_with_its_time_and_its_count() {
        let root = std::env::temp_dir().join(format!("conui-svg-many-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        for n in 0..200 {
            std::fs::write(root.join(format!("{n}.ttf")), b"").unwrap();
        }
        assert_eq!(files(vec![root.clone()], soon()).len(), 200);
        assert!(files(vec![root.clone()], Instant::now()).len() < 64);
        assert!(read(vec![root.clone()], Instant::now()).is_empty());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_font_is_given_on_without_the_pictures_in_it() {
        let font = |tags: &[&[u8; 4]]| {
            let mut data = vec![0, 1, 0, 0, 0, tags.len() as u8, 0, 0, 0, 0, 0, 0];
            for tag in tags {
                data.extend(*tag);
                data.extend([0; 12]);
            }
            data
        };
        let mut one = font(&[b"COLR", b"SVG ", b"glyf"]);
        without_pictures(&mut one, 0);
        assert_eq!(one, font(&[b"COLR", b"SVG!", b"glyf"]));
        // the second font of a collection, which starts behind the list
        let mut two = b"ttcf\0\x01\0\0\0\0\0\x02\0\0\0\0\0\0\0\x14".to_vec();
        let mut changed = two.clone();
        two.extend(font(&[b"SVG "]));
        changed.extend(font(&[b"SVG!"]));
        without_pictures(&mut two, 1);
        assert_eq!(two, changed);
        // and what is no font is left as it is
        for damaged in [&b""[..], b"ttcf", b"\0\x01\0\0\xff\xff", b"ttcf\0\x01\0\0\0\0\0\x01\xff\xff\xff\xff"] {
            let mut data = damaged.to_vec();
            without_pictures(&mut data, 0);
            assert_eq!(data, damaged);
        }
    }

    #[test]
    fn a_font_that_is_past_the_bytes_is_not_read() {
        let clock = Clock(None);
        let fonts = Fonts::of(&clock, folders());
        if fonts.all().db.is_empty() {
            return;
        }
        assert!(fonts.within(FontKey(0)).is_some());
        fonts.bytes.store(MAX_FONT_BYTES, Ordering::Relaxed);
        assert!(fonts.within(FontKey(0)).is_none());
        assert!(FontResolver::load(&fonts, FontKey(0)).is_none() && fonts.missing.load(Ordering::Relaxed));
        assert!(fonts.within(FontKey(u64::MAX)).is_none());
    }

    #[test]
    fn only_font_files_are_taken_and_a_folder_that_is_not_there_is_none() {
        let root = std::env::temp_dir().join(format!("conui-svg-fonts-{}", std::process::id()));
        std::fs::create_dir_all(root.join("a/b")).unwrap();
        for name in ["one.ttf", "a/two.OTF", "a/b/three.ttc", "a/note.txt", "a/b/ttf"] {
            std::fs::write(root.join(name), b"no font").unwrap();
        }
        let found = files(vec![root.clone(), root.join("none")], soon());
        let names: Vec<String> = found.iter().map(|p| p.file_name().unwrap().to_string_lossy().into_owned()).collect();
        assert_eq!(names, ["three.ttc", "two.OTF", "one.ttf"]);
        assert!(read(vec![root.clone()], soon()).is_empty(), "files that hold no font give none");
        std::fs::remove_dir_all(&root).unwrap();
    }
}

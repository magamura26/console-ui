//! Helpers of the tests: a folder of its own under the system's temporary
//! directory, removed when the test ends. The temporary directory may be
//! one that others write to, so the folder has a name nobody can guess, is
//! made new (never one that is there already) and, on Unix, is the user's
//! alone.

use std::collections::hash_map::RandomState;
use std::fs;
use std::hash::{BuildHasher, Hasher};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use crate::engine::Engine;
use crate::listing::Listing;
use crate::local::native;
use crate::location::{Flavor, Location};
use crate::text::Text;

static NEXT: AtomicU32 = AtomicU32::new(0);

/// The pairs for the links `rels` of the tree, with the texts they have now
/// (`allow.rs`): what a caller passes when the user said yes to them. A link
/// behind another one is named by where it is, after the other.
pub fn pairs(t: &TempTree, rels: &[&str]) -> crate::allow::Allowed {
    use crate::allow::Allowed;
    use crate::provider::Provider;
    let mut out = Allowed::none();
    for rel in rels {
        let link = t.path(rel);
        let text = crate::local::LocalProvider::new().read_link_checked(&link, &out, &crate::provider::Control::new()).expect(rel);
        out = out.and(&Allowed::new([(link, text)]));
    }
    out
}

pub struct TempTree {
    /// The folder, as a normalised local path.
    pub root: Text,
}

impl TempTree {
    pub fn new(tag: &str) -> TempTree {
        let n = NEXT.fetch_add(1, Ordering::Relaxed);
        let base = fs::canonicalize(std::env::temp_dir()).expect("the temporary directory exists");
        for _ in 0..8 {
            // the keys of a `RandomState` come from the system's random numbers
            let random = RandomState::new().build_hasher().finish();
            let dir = base.join(format!("connav-test-{random:016x}-{n}-{tag}"));
            let text =
                crate::location::normalize(&Text::from_os(dir.as_os_str()), Flavor::NATIVE).expect("a local path");
            let made = native(&text).expect("a native path");
            #[cfg(not(unix))]
            let builder = fs::DirBuilder::new();
            #[cfg(unix)]
            let builder = {
                let mut builder = fs::DirBuilder::new();
                std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
                builder
            };
            match builder.create(&made) {
                Ok(()) => return TempTree { root: text },
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => panic!("the test folder cannot be made: {e}"),
            }
        }
        panic!("no free name for a test folder");
    }

    /// The path of `rel` ("a/b.txt") inside the folder.
    pub fn path(&self, rel: &str) -> Text {
        let sep = if cfg!(windows) { "\\" } else { "/" };
        let mut out = self.root.clone();
        for part in rel.split('/') {
            out.push_str(sep);
            out.push_str(part);
        }
        out
    }

    pub fn native(&self, rel: &str) -> PathBuf {
        native(&self.path(rel)).expect("a native path")
    }

    pub fn location(&self) -> Location {
        Location::local(&self.root).expect("a location")
    }

    pub fn file(&self, rel: &str, data: &[u8]) {
        fs::write(self.native(rel), data).expect("the test file can be written");
    }

    pub fn dir(&self, rel: &str) {
        fs::create_dir_all(self.native(rel)).expect("the test folder can be made");
    }

    pub fn read(&self, rel: &str) -> Vec<u8> {
        fs::read(self.native(rel)).expect("the test file can be read")
    }

    /// A link `rel` to the folder `target`, for a folder that counts as one
    /// of another machine: a symbolic one, since a junction there is not
    /// followed. False where this machine does not permit them (Windows,
    /// without the Developer Mode and not elevated): the test is skipped then,
    /// and that is said.
    pub fn far_link(&self, rel: &str, target: &str) -> bool {
        #[cfg(unix)]
        std::os::unix::fs::symlink(self.native(target), self.native(rel)).expect("a symbolic link");
        #[cfg(windows)]
        if std::os::windows::fs::symlink_dir(self.path(target).to_os_lossy(), self.native(rel)).is_err() {
            eprintln!("symbolic links are not permitted here: the test is skipped");
            return false;
        }
        true
    }

    /// A junction `rel` that points to the folder `target` (Windows).
    #[cfg(windows)]
    pub fn junction(&self, rel: &str, target: &str) {
        let link = self.path(rel).to_string_lossy();
        let to = self.path(target).to_string_lossy();
        let out = std::process::Command::new("cmd")
            .args(["/d", "/c", "mklink", "/J", &link, &to])
            .output()
            .expect("cmd runs");
        assert!(out.status.success(), "mklink /J failed: {}", String::from_utf8_lossy(&out.stderr));
    }
}

/// The links go first, each one by itself: some lead to a device or to the
/// folder of the pipes, and no other program that tidies up is to find one.
/// Then the folder goes. This runs also when an assert of the test failed;
/// what is left then is said, and a test that ended well fails for it.
impl Drop for TempTree {
    fn drop(&mut self) {
        let Ok(dir) = native(&self.root) else { return };
        make_removable(&dir);
        // (another program may have something open for a moment)
        for wait in [0, 10, 50, 200, 1000, 3000] {
            std::thread::sleep(Duration::from_millis(wait));
            let _ = fs::remove_dir_all(&dir);
            if fs::symlink_metadata(&dir).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound) {
                return;
            }
        }
        let said = format!("the test folder {} is still there", dir.display());
        if std::thread::panicking() {
            eprintln!("{said}");
        } else {
            panic!("{said}");
        }
    }
}

/// Changes the rights of the entry at `path` itself with `icacls`; a link is
/// not followed (`/L`), and nothing below a folder is touched.
#[cfg(windows)]
fn icacls(path: &std::path::Path, how: &[&str]) -> bool {
    std::process::Command::new("icacls").arg(path).args(how).arg("/L").output().is_ok_and(|out| out.status.success())
}

/// The rights of one entry that a test changed: they are as they were when
/// this goes, also when an assert failed. Declare it after the `TempTree`.
#[cfg(windows)]
#[must_use]
pub struct Rights(PathBuf);

#[cfg(windows)]
impl Rights {
    /// `how`: what `icacls` is told.
    pub fn change(t: &TempTree, rel: &str, how: &[&str]) -> Rights {
        let guard = Rights(t.native(rel));
        assert!(icacls(&guard.0, how), "{rel}: {how:?}");
        guard
    }
}

#[cfg(windows)]
impl Drop for Rights {
    fn drop(&mut self) {
        icacls(&self.0, &["/reset"]);
    }
}

/// Removes every link below `dir`, and gives back the rights a test took
/// away, so that the folder can go.
fn make_removable(dir: &std::path::Path) {
    // (a list, not a call in a call: some tests make very deep trees)
    let mut folders = vec![dir.to_path_buf()];
    while let Some(dir) = folders.pop() {
        #[cfg(windows)]
        if fs::read_dir(&dir).is_err() {
            icacls(&dir, &["/reset"]);
        }
        let found = match fs::read_dir(&dir) {
            Ok(found) => found,
            Err(e) => {
                eprintln!("{} cannot be listed: {e}", dir.display());
                continue;
            }
        };
        for item in found.flatten() {
            let path = item.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                let gone = || fs::remove_dir(&path).or_else(|_| fs::remove_file(&path));
                #[cfg(windows)]
                let gone = || {
                    gone().or_else(|_| {
                        // (a test took the rights of the link itself away)
                        icacls(&path, &["/reset"]);
                        gone()
                    })
                };
                if let Err(e) = gone() {
                    eprintln!("the link {} cannot be removed: {e}", path.display());
                }
                continue;
            }
            let mut perms = meta.permissions();
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                perms.set_mode(perms.mode() | 0o700);
            }
            #[cfg(windows)]
            #[allow(clippy::permissions_set_readonly_false)]
            perms.set_readonly(false);
            let _ = fs::set_permissions(&path, perms);
            if meta.is_dir() {
                folders.push(path);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Nothing is left of a tree with a link out of it and rights that were
    /// taken away, when the test ended well and when it did not, and what
    /// the link leads to is as it was.
    #[test]
    fn a_tree_goes_with_its_links() {
        let far = TempTree::new("util-far");
        far.dir("in");
        far.file("in/f", b"stays");
        for fails in [false, true] {
            let mut root = PathBuf::new();
            let run = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let t = TempTree::new("util-links");
                root = native(&t.root).unwrap();
                t.dir("d/shut");
                #[cfg(unix)]
                std::os::unix::fs::symlink(far.native("in"), t.native("d/shut/link")).unwrap();
                #[cfg(windows)]
                {
                    crate::sys::windows::create_raw_junction(&format!("\\??\\{}", far.path("in").to_string_lossy()), &t.native("d/shut/link")).unwrap();
                    // (no guard: what a test forgot)
                    assert!(icacls(&t.native("d/shut/link"), &["/inheritance:r"]));
                    assert!(icacls(&t.native("d/shut"), &["/inheritance:r"]));
                    assert!(fs::read_dir(t.native("d/shut")).is_err());
                }
                #[cfg(unix)]
                fs::set_permissions(t.native("d/shut"), std::os::unix::fs::PermissionsExt::from_mode(0)).unwrap();
                assert!(!fails, "this test is to fail here");
            }));
            assert_eq!(run.is_err(), fails);
            assert!(fs::symlink_metadata(&root).is_err(), "{fails}");
        }
        assert_eq!(far.read("in/f"), b"stays");
    }
}

/// Polls `listing` until it is complete and nothing is on its way.
pub fn settle(listing: &Listing) {
    let began = Instant::now();
    loop {
        listing.poll();
        if !listing.busy() {
            listing.poll();
            if !listing.busy() {
                return;
            }
        }
        assert!(began.elapsed() < Duration::from_secs(60), "the listing does not settle");
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// Waits until the engine has no work going on.
pub fn idle(engine: &Engine) {
    let began = Instant::now();
    loop {
        let _ = engine.poll();
        if !engine.busy() {
            return;
        }
        assert!(began.elapsed() < Duration::from_secs(60), "the engine does not get idle");
        std::thread::sleep(Duration::from_millis(1));
    }
}

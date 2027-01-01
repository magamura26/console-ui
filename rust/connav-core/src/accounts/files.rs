//! The accounts of `/etc/passwd` and `/etc/group`, and what the system's
//! configuration names besides them, read without the system's own lookup
//! (`accounts.rs`, "Who is asked").
//!
//! A row is `name:password:number:...`; only the first three fields are
//! looked at, so a group may have any number of members. Rows that the C
//! library does not count are none here either: a comment, an empty name, no
//! number, and those that begin with `+` or `-`, which name another source
//! (that one is in the configuration as `compat`). Of two rows with one
//! number, or with one name, the first is the one that is found.
//!
//! Bounds: `MAX_HEAD` bytes for the three fields (a row that needs more is no
//! account), `MAX_NAME` for a name (the system has no longer one, so such a row
//! is none either), `MAX_BYTES` for a file, `MAX_ROWS` rows, `MAX_NAMES` bytes of
//! names, and the caller's time. `Table::end` says which of them ended the
//! reading: an account that is not in a table that is not whole may be in the
//! file. What was read is kept until the file is another one, also when a bound
//! ended it, but not when the time did: the next caller may have more.
//!
//! The files are read as every other file is: when `/etc/passwd` is a link
//! into another machine that nobody allowed, the error is `network-link`.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::{Kind, MAX_NAMES, MAX_ROWS};
use crate::allow::Allowed;
use crate::error::{Code, Result};
use crate::events::lock;
use crate::local::LocalProvider;
use crate::provider::{Control, Provider, Stat};
use crate::text::Text;

/// Bytes of the name, the password and the number of one row, at the most.
const MAX_HEAD: usize = 4096;
/// Bytes of a name, at the most: `LOGIN_NAME_MAX` of Linux, macOS and the BSDs
/// is 256 at the most, with the NUL at the end.
const MAX_NAME: usize = 255;
/// Bytes of one file that are read, at the most.
const MAX_BYTES: u64 = 64 << 20;
/// The same for the configuration.
const MAX_SWITCH: u64 = 1 << 20;

/// What ended the reading of a file.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum End {
    /// Nothing is left.
    #[default]
    All,
    /// It has more than is read of a file.
    Bound,
    /// The caller's time was over.
    Time,
    /// An error of the file system, after some rows.
    Broken,
}

/// What a file holds.
#[derive(Clone, Debug, Default)]
pub struct Table {
    /// `(id, name)` in the order of the file.
    pub rows: Vec<(u32, Text)>,
    pub end: End,
    /// The places in `rows`, by the number and by the name, and those with the
    /// same one in the order of the file.
    by_id: Vec<u32>,
    by_name: Vec<u32>,
    names: usize,
}

impl Table {
    pub fn is_whole(&self) -> bool {
        self.end == End::All
    }

    pub fn name(&self, id: u32) -> Option<&Text> {
        let at = self.by_id.partition_point(|at| self.rows[*at as usize].0 < id);
        self.by_id.get(at).map(|at| &self.rows[*at as usize]).filter(|row| row.0 == id).map(|row| &row.1)
    }

    pub fn id(&self, name: &Text) -> Option<u32> {
        let at = self.by_name.partition_point(|at| self.rows[*at as usize].1.as_bytes() < name.as_bytes());
        self.by_name.get(at).map(|at| &self.rows[*at as usize]).filter(|row| row.1 == *name).map(|row| row.0)
    }

    /// False: there is no room for the row.
    fn add(&mut self, id: u32, name: &[u8]) -> bool {
        if self.rows.len() == MAX_ROWS || self.names + name.len() > MAX_NAMES {
            return false;
        }
        self.names += name.len();
        self.rows.push((id, Text::from_bytes(name)));
        true
    }

    fn sort(&mut self) {
        let all: Vec<u32> = (0..self.rows.len() as u32).collect();
        let rows = &self.rows;
        (self.by_id, self.by_name) = (all.clone(), all);
        // (the sort keeps the order of what is equal)
        self.by_id.sort_by_key(|at| rows[*at as usize].0);
        self.by_name.sort_by(|a, b| rows[*a as usize].1.as_bytes().cmp(rows[*b as usize].1.as_bytes()));
    }
}

/// Which file it was: volume, number, size, the time of its content and that
/// of its facts.
type Which = (Option<u64>, Option<u64>, Option<u64>, Option<i128>, Option<i128>);

/// The tables of `/etc/passwd` and `/etc/group`, as far as they are read.
static KEPT: Mutex<[Option<(Which, Arc<Table>)>; 2]> = Mutex::new([None, None]);

/// The accounts of the file for `kind`.
pub fn read(kind: Kind, timeout: Duration) -> Result<Arc<Table>> {
    let (path, at) = match kind {
        Kind::Users => ("/etc/passwd", 0),
        Kind::Groups => ("/etc/group", 1),
    };
    let ctl = Control::with_timeout(timeout);
    let now = LocalProvider::new().stat_checked(&Text::from(path), true, &Allowed::none(), &ctl).ok().and_then(|e| which(e.stat.as_ref()?));
    if let Some((then, table)) = &lock(&KEPT)[at] {
        if now.is_some() && now.as_ref() == Some(then) {
            return Ok(table.clone());
        }
    }
    let table = Arc::new(read_file(path, &ctl)?);
    if let Some(now) = &now {
        keep(at, now, &table);
    }
    Ok(table)
}

fn keep(at: usize, now: &Which, table: &Arc<Table>) {
    if matches!(table.end, End::All | End::Bound) {
        lock(&KEPT)[at] = Some((*now, table.clone()));
    }
}

fn which(st: &Stat) -> Option<Which> {
    st.ino.map(|ino| (st.dev, Some(ino), st.size, st.mtime_ns, st.change_ns))
}

fn read_file(path: &str, ctl: &Control) -> Result<Table> {
    let mut table = Table::default();
    let read = each_line(path, MAX_BYTES, MAX_HEAD, ctl, &mut |line| {
        account(line).is_none_or(|(id, name)| table.add(id, name))
    });
    table.end = match read {
        Ok(true) => End::All,
        Ok(false) if ctl.check().is_err() => End::Time,
        Ok(false) => End::Bound,
        // (a system without the file has no account in it)
        Err(e) if e.code == Code::NotFound => End::All,
        // what was read until then is there
        Err(_) if ctl.check().is_err() => End::Time,
        Err(e) if table.rows.is_empty() => return Err(e),
        Err(_) => End::Broken,
    };
    table.sort();
    Ok(table)
}

/// The first `head` bytes of each line of the file, without its end, until
/// `each` says stop. True: these were all; false: `each`, the bound `most` or
/// the time ended it.
fn each_line(path: &str, most: u64, head: usize, ctl: &Control, each: &mut dyn FnMut(&[u8]) -> bool) -> Result<bool> {
    let mut file = LocalProvider::new().open_read_checked(&Text::from(path), &Allowed::none(), ctl)?;
    let mut buf = vec![0u8; 64 << 10];
    let (mut at, mut line, mut some) = (0u64, Vec::with_capacity(256), false);
    loop {
        if at >= most || ctl.check().is_err() {
            return Ok(false);
        }
        let n = file.read_at(at, &mut buf)?;
        if n == 0 {
            // (a last line without an end)
            return Ok(!some || each(&line));
        }
        at += n as u64;
        let mut parts = buf[..n].split(|b| *b == b'\n').peekable();
        while let Some(part) = parts.next() {
            line.extend_from_slice(&part[..part.len().min(head - line.len())]);
            some |= !part.is_empty();
            if parts.peek().is_some() {
                if !each(&line) {
                    return Ok(false);
                }
                line.clear();
                some = false;
            }
        }
    }
}

/// The number and the name of a row (module text).
fn account(line: &[u8]) -> Option<(u32, &[u8])> {
    let line = line.trim_ascii_start();
    let mut fields = line.split(|b| *b == b':');
    let name = fields.next().filter(|name| !name.is_empty() && name.len() <= MAX_NAME && !matches!(name[0], b'#' | b'+' | b'-') && !name.contains(&0))?;
    let id = fields.nth(1)?;
    // (a number that the head of the row ends in may go on)
    let whole = line.len() < MAX_HEAD || fields.next().is_some();
    let digits = whole && !id.is_empty() && id.iter().all(u8::is_ascii_digit);
    let id = digits.then(|| std::str::from_utf8(id).ok()?.parse().ok()).flatten()?;
    Some((id, name))
}

/// Does the system's configuration name more than the files for accounts of
/// `kind`?
pub fn elsewhere(kind: Kind) -> bool {
    // (there the system asks a service of its own, and has no such file)
    if cfg!(target_vendor = "apple") {
        return true;
    }
    switch("/etc/nsswitch.conf", kind)
}

/// nsswitch.conf(5): a line is `passwd: files sss [NOTFOUND=return] ldap`.
/// Without a line, and without the file, the C library takes the files.
fn switch(path: &str, kind: Kind) -> bool {
    let want: &[u8] = match kind {
        Kind::Users => b"passwd",
        Kind::Groups => b"group",
    };
    let mut other = false;
    let read = each_line(path, MAX_SWITCH, MAX_HEAD, &Control::with_timeout(Duration::from_secs(1)), &mut |line| {
        let line = line.split(|b| *b == b'#').next().unwrap_or_default();
        let Some(colon) = line.iter().position(|b| *b == b':') else { return true };
        if line[..colon].trim_ascii().eq_ignore_ascii_case(want) {
            other |= names_more(&line[colon + 1..]);
        }
        true
    });
    match read {
        Ok(all) => other || !all,
        Err(e) => e.code != Code::NotFound,
    }
}

/// Is there a source besides `files` in the text behind the colon? What is
/// in brackets says what to do with an answer and names nobody.
fn names_more(sources: &[u8]) -> bool {
    let (mut inside, mut word, mut found) = (false, Vec::new(), false);
    for b in sources.iter().chain(b" ") {
        match b {
            b'[' => inside = true,
            b']' => inside = false,
            _ if inside => continue,
            b if b.is_ascii_whitespace() => {}
            b => {
                word.push(*b);
                continue;
            }
        }
        found |= !word.is_empty() && word != b"files";
        word.clear();
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rows() {
        for (line, want) in [
            (&b"root:x:0:0:root:/root:/bin/sh"[..], Some((0, &b"root"[..]))),
            (b"  a b:*:7", Some((7, b"a b"))),
            (b"n:x:4294967295:", Some((4294967295, b"n"))),
            (b"n\xff:x:07:", Some((7, b"n\xff"))),
            (b"n:x:4294967296:", None),
            (b"n:x:-1:", None),
            (b"n:x:+1:", None),
            (b"n:x: 1:", None),
            (b"n:x::", None),
            (b"n:x", None),
            (b"n", None),
            (b":x:1:", None),
            (b"", None),
            (b"#n:x:1:", None),
            (b"+n:x:1:", None),
            (b"-n:x:1:", None),
            (b"+", None),
            (b"a\0b:x:1:", None),
            (&[&[b'n'; MAX_NAME][..], b":x:1:"].concat(), Some((1, &[b'n'; MAX_NAME][..]))),
            (&[&[b'n'; MAX_NAME + 1][..], b":x:1:"].concat(), None),
        ] {
            assert_eq!(account(line), want, "{:?}", String::from_utf8_lossy(line));
        }
        // a number that is cut by the bound is no number
        let long = [&b"n:"[..], &[b'x'; MAX_HEAD - 5], b":12"].concat();
        assert_eq!((long.len(), account(&long)), (MAX_HEAD, None));
        assert_eq!(account(&long[1..]), None);
        let short = [&b"n:"[..], &[b'x'; MAX_HEAD - 6], b":12"].concat();
        assert_eq!(account(&short), Some((12, &b"n"[..])));
    }

    #[test]
    fn sources() {
        for (text, more) in [
            (" files", false),
            ("files", false),
            ("\tfiles [NOTFOUND=return]", false),
            (" files [SUCCESS=merge]files", false),
            ("", false),
            (" files sss", true),
            (" sss files", true),
            (" files[NOTFOUND=return]ldap", true),
            (" compat", true),
            (" files systemd", true),
            (" [NOTFOUND=return", false),
            (" filesystem", true),
        ] {
            assert_eq!(names_more(text.as_bytes()), more, "{text:?}");
        }
    }

    #[test]
    fn files_of_a_test() {
        let t = crate::testutil::TempTree::new("accounts");
        let path = |name: &str| t.native(name).to_str().unwrap().to_string();
        let long = "m,".repeat(200_000);
        t.file("passwd", b"root:x:0:0::/:\n+@far::::::\nu:x:5:5\nother:x:5:5\nu:x:6:6\n\nlast:x:9");
        t.file("group", format!("g:x:1:{long}\nbeyond:x:{}1:\nh:x:2:", "0".repeat(MAX_HEAD)).as_bytes());
        t.file("switch", b"# passwd: ldap\npasswd : files # sss\nGROUP: files [NOTFOUND=return] nis\nhosts: dns\n");
        let get = |kind, name: &str| (read_file(&path(name), &Control::new()).unwrap(), switch(&path("switch"), kind));
        let (users, more) = get(Kind::Users, "passwd");
        assert_eq!((users.is_whole(), more), (true, false));
        let row = |id, name: &str| (id, Text::from(name));
        assert_eq!(users.rows, [row(0, "root"), row(5, "u"), row(5, "other"), row(6, "u"), row(9, "last")]);
        assert_eq!((users.name(5), users.id(&Text::from("u"))), (Some(&Text::from("u")), Some(5)));
        assert_eq!((users.name(7), users.id(&Text::from("+@far"))), (None, None));
        // a group with many members, and a row that is too long before them
        let (groups, more) = get(Kind::Groups, "group");
        assert_eq!((groups.rows.clone(), groups.is_whole(), more), (vec![row(1, "g"), row(2, "h")], true, true));
        // no such file; no time; a folder
        let none = read_file(&path("none"), &Control::new()).unwrap();
        assert_eq!((none.rows.len(), none.is_whole(), switch(&path("none"), Kind::Users)), (0, true, false));
        assert_eq!(read_file(&path("passwd"), &Control::with_timeout(Duration::ZERO)).unwrap().end, End::Time);
        t.dir("folder");
        assert!(read_file(&path("folder"), &Control::new()).is_err());
        assert!(switch(&path("folder"), Kind::Users));
        // more rows than are taken
        t.file("many", (0..=MAX_ROWS).map(|i| format!("n{i}:x:{i}:\n")).collect::<String>().as_bytes());
        let many = read_file(&path("many"), &Control::new()).unwrap();
        assert_eq!((many.rows.len(), many.end), (MAX_ROWS, End::Bound));
        assert_eq!((many.name(77), many.id(&Text::from("n99999"))), (Some(&Text::from("n77")), Some(99999)));
        // fewer, with long names
        let name = |i: usize| format!("{i:0>MAX_NAME$}");
        t.file("wide", (0..MAX_NAMES / MAX_NAME + 9).map(|i| name(i) + "::" + &i.to_string() + "\n").collect::<String>().as_bytes());
        let wide = read_file(&path("wide"), &Control::new()).unwrap();
        assert_eq!((wide.rows.len(), wide.end), (MAX_NAMES / MAX_NAME, End::Bound));
        assert_eq!(wide.id(&Text::from(name(1234))), Some(1234));
        // a pipe is not waited for
        crate::sys::unix::mkfifo(&t.native("pipe"), 0o600).unwrap();
        assert!(read_file(&path("pipe"), &Control::new()).is_err());
    }

    /// The table is kept, and read anew when the file is another one.
    #[test]
    fn a_table_is_kept() {
        let _turn = lock(&crate::accounts::TURN);
        let (one, two) = (read(Kind::Users, Duration::from_secs(9)).unwrap(), read(Kind::Users, Duration::from_secs(9)).unwrap());
        assert!(Arc::ptr_eq(&one, &two));
        // (one a bound ended is kept as well)
        let mut cut = (*one).clone();
        cut.end = End::Bound;
        lock(&KEPT)[0].as_mut().unwrap().1 = Arc::new(cut);
        assert_eq!(read(Kind::Users, Duration::ZERO).unwrap().end, End::Bound);
        // but not one the time ended
        lock(&KEPT)[1] = None;
        assert_eq!(read(Kind::Groups, Duration::ZERO).unwrap().end, End::Time);
        assert!(lock(&KEPT)[1].is_none());
        // and from an empty place on
        let kept = |end| {
            lock(&KEPT)[1] = None;
            keep(1, &(Some(1), Some(1), None, None, None), &Arc::new(Table { end, ..Table::default() }));
            lock(&KEPT)[1].take().is_some_and(|(_, table)| table.rows.is_empty())
        };
        assert_eq!([End::Time, End::Broken, End::Bound].map(kept), [false, false, true]);
        lock(&KEPT)[0].as_mut().unwrap().0 .2 = Some(1);
        let again = read(Kind::Users, Duration::from_secs(9)).unwrap();
        assert!(!Arc::ptr_eq(&one, &again) && again.is_whole());
    }
}

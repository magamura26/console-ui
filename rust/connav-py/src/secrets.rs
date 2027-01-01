//! The binding of the secret store (`connav_core::secrets`,
//! `engine.secrets`): the passwords a user saved, encrypted under one master
//! password, in one file. The rules of the boundary are at the top of
//! `lib.rs`; `connav_core::secrets` has the form of the file and the rest.
//!
//! ```text
//! secrets_file(engine, path)
//!     names the file of the store: a full path of this machine
//!     (`state.path("secrets")`). Before it the state is "none" and nothing
//!     can be made. A path that is another one than before locks the store.
//! secrets_state(engine) -> "none" | "locked" | "open"
//!     none: there is no file. locked: there is one, and its key is not in
//!     memory (also a file that is no store: `secrets_unlock` says what is
//!     wrong with it). open: the key is in memory. Asks the file system
//!     whether the file is there, and nothing more.
//! secrets_create(engine, master)
//!     makes the file, with no item, and opens the store. About a second.
//! secrets_unlock(engine, master)
//!     opens the store. About a second.
//! secrets_lock(engine)
//!     wipes the key. The file stays. A `secrets_unlock`, `secrets_create`
//!     or `secrets_change` of another thread that is under way does not
//!     open the store afterwards: the first one answers `secrets-locked`.
//! secrets_change(engine, old, new)
//!     another master password: every item is encrypted again, and the file
//!     replaced when all of them are. The store is open afterwards. On an
//!     error the file is as it was. About two seconds.
//! secrets_put(engine, name, value)
//!     saves the text `value` under `name`, over what was there. The store
//!     is open.
//! secrets_has(engine, name) -> bool
//!     is there an item `name`? Needs no key: names are not secret.
//! secrets_drop(engine, name) -> bool
//!     takes the item out of the file; False: there was none. Needs no key.
//! secrets_import_netbox(engine, kind, text, user, host, port=None) -> str
//!     reads the scrambled password `text` of a NetBox session file back and
//!     saves it for the account: `kind` "sftp" or "scp" (one item for both) or
//!     "ftp", `user` and `host` as the file has them. The store is open. How
//!     it went, and never the password:
//!       "stored"           it is saved, over what the account had
//!       "no fit"           it is of another user or host, or of a version that
//!                          did not say of whom: not saved
//!       "master password"  a master password of NetBox protects it: not saved
//!       "empty"            there is none
//!       "unreadable"       the text is no scrambled password, or longer than
//!                          4096 digits
//! secrets_reset(engine)
//!     deletes the file, with every item, and wipes the key: for a master
//!     password that is forgotten. Needs no key.
//! ```
//!
//! No call gives a value, a key or a master password to Python: there is no
//! `secrets_get`. `secrets_put` and `secrets_import_netbox` take a value from
//! Python, and the master password comes from there too (somebody typed them on a screen): that is
//! the one direction. The engine's own session code reads a value, inside
//! the engine.
//!
//! `master`, `old`, `new` and `value` are `str`. The engine works on their
//! UTF-8 bytes, in a copy that it wipes; the `str` itself is the
//! interpreter's and cannot be wiped. A `str` that is no text (half a
//! character, a lone surrogate) is `invalid-argument`, and the error does not
//! hold it.
//!
//! A name: 1 to 128 printable ASCII characters without `"` and `\`, no blank
//! at either end. A value: 1 to 1023 bytes without NUL, carriage return and
//! line feed. A master password: 1 to 1024 bytes.
//!
//! Errors (`EngineError.code`):
//!
//! ```text
//! secrets-locked    the store is not open; also when another program gave
//!                   the file another master password: the key is wiped;
//!                   secrets_unlock: it was locked while it was opened
//! secrets-wrong     the master password does not open the file
//! exists            secrets_create: there is a file; any call that writes:
//!                   the name of the store's part file
//!                   (`secrets.json.connav-part`) is taken by a folder, a
//!                   link or a file of another user (`path` names it)
//! not-found         secrets_unlock, secrets_change, secrets_put: there is none
//! corrupt           the file is no store (`detail` names the part)
//! unsupported       a store of a later version; a link at the file's name
//! changed           another program wrote the file while this call did:
//!                   nothing was replaced
//! rights-not-kept   the file cannot be made for its owner alone here:
//!                   nothing was written
//! limit             more than 1024 items; a file of more than 4 MiB
//! invalid-argument  an empty master password, a name or a value that may
//!                   not be one, no file named yet
//! ```
//!
//! and what the file system says. No error holds a master password, a key or
//! a value.
//!
//! Every call releases the interpreter lock: all of them read the file, and
//! `secrets_create`, `secrets_unlock` and `secrets_change` compute for a
//! second or two (Argon2id with 64 MiB).

use std::ffi::OsString;

use pyo3::prelude::*;
use pyo3::types::PyString;

use connav_core::netbox::{self, Kind};
use connav_core::secrets::Secret;

use crate::{invalid, number, raise, text_in};

/// The bytes of a `str` that is secret, as a copy that wipes itself.
pub(crate) fn secret_in(given: &Bound<'_, PyAny>, what: &str) -> PyResult<Secret> {
    // (the interpreter's own error would hold the text)
    let no_text = || invalid(format!("{what}: a str that is a text"));
    let text = given.cast::<PyString>().map_err(|_| no_text())?;
    Ok(Secret::new(text.to_str().map_err(|_| no_text())?.as_bytes()))
}

/// A name of an item: a `str`; what is none is refused by the store's rule.
fn name_in(given: &Bound<'_, PyAny>) -> PyResult<String> {
    let no_name = || invalid("name: a str");
    given.cast::<PyString>().map_err(|_| no_name())?.to_str().map(str::to_string).map_err(|_| no_name())
}

#[pyfunction]
fn secrets_file(py: Python<'_>, engine: &Bound<'_, crate::Engine>, path: OsString) -> PyResult<()> {
    let path = text_in(path);
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.set_file(&path)).map_err(raise)
}

#[pyfunction]
fn secrets_state(py: Python<'_>, engine: &Bound<'_, crate::Engine>) -> &'static str {
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.state()).as_str()
}

#[pyfunction]
fn secrets_create(py: Python<'_>, engine: &Bound<'_, crate::Engine>, master: &Bound<'_, PyAny>) -> PyResult<()> {
    let master = secret_in(master, "master")?;
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.create(&master)).map_err(raise)
}

#[pyfunction]
fn secrets_unlock(py: Python<'_>, engine: &Bound<'_, crate::Engine>, master: &Bound<'_, PyAny>) -> PyResult<()> {
    let master = secret_in(master, "master")?;
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.unlock(&master)).map_err(raise)
}

#[pyfunction]
fn secrets_lock(py: Python<'_>, engine: &Bound<'_, crate::Engine>) {
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.lock());
}

#[pyfunction]
fn secrets_change(py: Python<'_>, engine: &Bound<'_, crate::Engine>, old: &Bound<'_, PyAny>, new: &Bound<'_, PyAny>) -> PyResult<()> {
    let (old, new) = (secret_in(old, "old")?, secret_in(new, "new")?);
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.change(&old, &new)).map_err(raise)
}

#[pyfunction]
fn secrets_put(py: Python<'_>, engine: &Bound<'_, crate::Engine>, name: &Bound<'_, PyAny>, value: &Bound<'_, PyAny>) -> PyResult<()> {
    let (name, value) = (name_in(name)?, secret_in(value, "value")?);
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.put(&name, &value)).map_err(raise)
}

/// The text of a field of an account that is no secret.
fn field_in(given: &Bound<'_, PyAny>, what: &str) -> PyResult<String> {
    let no_text = || invalid(format!("{what}: a str that is a text"));
    given.cast::<PyString>().map_err(|_| no_text())?.to_str().map(str::to_string).map_err(|_| no_text())
}

#[pyfunction]
#[pyo3(signature = (engine, kind, text, user, host, port=None))]
fn secrets_import_netbox(
    py: Python<'_>,
    engine: &Bound<'_, crate::Engine>,
    kind: &str,
    text: &Bound<'_, PyAny>,
    user: &Bound<'_, PyAny>,
    host: &Bound<'_, PyAny>,
    port: Option<Bound<'_, PyAny>>,
) -> PyResult<&'static str> {
    let kind = match kind {
        "sftp" | "scp" => Kind::Ssh,
        "ftp" => Kind::Ftp,
        _ => return Err(invalid("kind: \"sftp\", \"scp\" or \"ftp\"")),
    };
    let (text, user, host) = (secret_in(text, "text")?, field_in(user, "user")?, field_in(host, "host")?);
    let port = port.as_ref().map(number::<u32>).transpose()?;
    let engine = &engine.get().inner;
    py.detach(|| netbox::import(&engine.secrets, kind, &text, &user, &host, port)).map(netbox::Answer::as_str).map_err(raise)
}

#[pyfunction]
fn secrets_has(py: Python<'_>, engine: &Bound<'_, crate::Engine>, name: &Bound<'_, PyAny>) -> PyResult<bool> {
    let name = name_in(name)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.has(&name)).map_err(raise)
}

#[pyfunction]
fn secrets_drop(py: Python<'_>, engine: &Bound<'_, crate::Engine>, name: &Bound<'_, PyAny>) -> PyResult<bool> {
    let name = name_in(name)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.drop_item(&name)).map_err(raise)
}

#[pyfunction]
fn secrets_reset(py: Python<'_>, engine: &Bound<'_, crate::Engine>) -> PyResult<()> {
    let engine = &engine.get().inner;
    py.detach(|| engine.secrets.reset()).map_err(raise)
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(secrets_file, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_state, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_create, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_unlock, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_lock, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_change, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_put, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_import_netbox, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_has, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_drop, m)?)?;
    m.add_function(wrap_pyfunction!(secrets_reset, m)?)?;
    Ok(())
}

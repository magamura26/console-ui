//! The file engine of connav.
//!
//! Nothing in this crate knows about Python: `connav-py` converts at the
//! boundary and calls in here, so `cargo test -p connav-core` covers the
//! engine directly. There is no second implementation: connav does not run
//! without this crate.
//!
//! Rules every module keeps (plan, call 5):
//!
//! * the engine owns its data and its threads; a caller gets copies;
//! * a call that can block does its work on an engine thread, or is marked as
//!   blocking so the binding releases the interpreter lock around it;
//! * a caller learns about progress and results from the event queue
//!   (`Engine::poll`), never from a callback;
//! * what a caller can see of a listing changes only inside a call that
//!   caller makes (`Listing::poll` and the other methods), never by itself;
//! * `unsafe` is written only under `sys/`;
//! * a file system call never ends in `unwrap` or `expect`: it gives an
//!   [`Error`] with a stable code, the system's error number and the path.
//!
//! Map: [`text`] (the string type that holds any file name), [`error`],
//! [`location`] (provider id plus path, and its text form), [`provider`]
//! (the trait every file system implements), [`local`] (this machine's
//! files), [`mask`] (Far masks), [`filter`] (size, time and
//! attributes), [`pattern`] (regular expressions a user typed), [`listing`] (a directory as rows: scan,
//! sort, filter, on an engine thread), [`roots`] (drives and mount points),
//! [`events`] (the queue), [`engine`] (what holds it all together), `sys`
//! (platform calls). The modules of later phases are declared below so that
//! nobody edits this list again.

pub mod accounts;
pub mod allow;
pub mod engine;
pub mod error;
pub mod events;
pub mod filter;
pub mod inode;
pub mod listing;
pub mod local;
pub mod location;
pub mod mask;
pub(crate) mod mounts;
pub mod pattern;
pub mod provider;
pub mod roots;
pub mod sniff;
pub mod sys;
pub mod text;

// Filled by later phases; see the comment at the top of each file.
pub mod archive;
pub mod askpass;
pub mod compare;
pub mod find;
pub mod ftp;
pub mod jobs;
pub mod netbox;
pub mod ops;
pub mod people;
pub mod remotesh;
pub mod rename;
pub mod scpshell;
pub mod secrets;
pub mod sftp;
pub mod sshbuild;
pub mod sshproc;
pub mod temp;
pub mod trash;

#[cfg(test)]
pub(crate) mod testutil;

pub use allow::Allowed;
pub use engine::Engine;
pub use error::{Code, Error, Result};
pub use location::Location;
pub use text::Text;

/// Version of the interface between this engine and `apps/connav`.
/// `apps/connav/core/engine.py` holds the same number and refuses an engine
/// with another one. Raise both when a function, an event tuple, an error
/// code or a row changes its meaning; adding a function does not need it.
pub const ENGINE_ABI: u32 = 18;

//! Platform calls. Every `unsafe` block of the engine is in this directory
//! (`windows.rs`, `unix.rs`, the rights of a file in `rights_windows.rs`
//! and `rights_unix.rs`, the named pipe of `pipe_windows.rs`, and the job
//! of `job_windows.rs`), each behind a safe function that takes and returns
//! plain Rust values.
//!
//! This file has no `unsafe`: it starts the engine's threads and counts them.

use std::io;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

#[cfg_attr(unix, path = "rights_unix.rs")]
#[cfg_attr(windows, path = "rights_windows.rs")]
pub mod rights;
#[cfg(windows)]
#[path = "job_windows.rs"]
pub mod job;
#[cfg(windows)]
#[path = "pipe_windows.rs"]
pub mod pipe;
#[cfg(unix)]
pub mod unix;
#[cfg(windows)]
pub mod windows;

static THREADS: AtomicUsize = AtomicUsize::new(0);

/// One running thread in the count of the process and, when it has one,
/// in the count of its engine.
struct Counted(Option<Arc<AtomicUsize>>);

impl Drop for Counted {
    fn drop(&mut self) {
        THREADS.fetch_sub(1, Ordering::AcqRel);
        if let Some(own) = &self.0 {
            own.fetch_sub(1, Ordering::AcqRel);
        }
    }
}

/// Starts an engine thread called `connav-<name>`. Every thread of the
/// engine starts here, so that it is counted (`live_threads`) and, on
/// Windows, never shows the system's "no disk in the drive" box.
///
/// The thread is not joined: it holds only data of the engine, ends by
/// itself when its work is done or cancelled, and must not make the
/// interpreter wait at exit for a drive that does not answer.
pub fn spawn<F>(name: &str, work: F) -> io::Result<()>
where
    F: FnOnce() + Send + 'static,
{
    spawn_sized(name, None, work)
}

/// `spawn` for a thread whose work goes deep: `stack` is the size of its
/// stack in bytes (`std::thread::Builder::stack_size`; without it a thread
/// of the standard library has 2 MiB). The system keeps the address range
/// and gives memory only to the part that is used.
pub fn spawn_sized<F>(name: &str, stack: Option<usize>, work: F) -> io::Result<()>
where
    F: FnOnce() + Send + 'static,
{
    start(name, stack, None, work)
}

/// `spawn_sized` for a thread of one engine: it is counted in `own` too,
/// from this call until the thread has ended (`Engine::threads`).
pub fn spawn_in<F>(name: &str, stack: Option<usize>, own: &Arc<AtomicUsize>, work: F) -> io::Result<()>
where
    F: FnOnce() + Send + 'static,
{
    start(name, stack, Some(own.clone()), work)
}

fn start<F>(name: &str, stack: Option<usize>, own: Option<Arc<AtomicUsize>>, work: F) -> io::Result<()>
where
    F: FnOnce() + Send + 'static,
{
    THREADS.fetch_add(1, Ordering::AcqRel);
    if let Some(own) = &own {
        own.fetch_add(1, Ordering::AcqRel);
    }
    let counted = Counted(own);
    let mut builder = std::thread::Builder::new().name(format!("connav-{name}"));
    if let Some(bytes) = stack {
        builder = builder.stack_size(bytes);
    }
    let started = builder.spawn(move || {
        let _counted = counted;
        quiet_errors();
        work();
    });
    // on failure the closure, and with it the count, is dropped here
    started.map(drop)
}

/// Engine threads that are running now, in every engine of the process.
pub fn live_threads() -> usize {
    THREADS.load(Ordering::Acquire)
}

/// For the calling thread: a missing disk or an unreadable drive is an
/// error code, never a dialog box of the system. Engine threads call it at
/// their start; a binding call that touches a drive on the caller's thread
/// holds a `windows::ErrorMode` instead, which puts the old mode back.
pub fn quiet_errors() {
    #[cfg(windows)]
    windows::set_quiet_errors();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;

    #[test]
    fn a_thread_is_counted_while_it_runs() {
        let (go, wait) = mpsc::channel::<()>();
        let (said, heard) = mpsc::channel::<usize>();
        spawn("test", move || {
            said.send(live_threads()).ok();
            wait.recv().ok();
        })
        .unwrap();
        assert!(heard.recv().unwrap() >= 1);
        go.send(()).unwrap();
    }
}

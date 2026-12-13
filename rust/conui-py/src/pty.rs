//! Bindings of `conui_core::drain` for `conmux/host.py` (Unix only: the
//! functions are not in the module elsewhere, and callers look them up with
//! `getattr`).
//!
//!     data, state, reads = pty_drain(fd, budget, chunk=65536)
//!     data, state, reads = pty_drain_wait(fd, wake_fd, timeout_ms, budget, chunk=65536)
//!
//! `data` is one `bytes` with everything read, `reads` the number of reads
//! that returned data, `state` why it stopped: `DRAIN_AGAIN` (0, EAGAIN),
//! `DRAIN_BUDGET` (1, `budget` bytes read), `DRAIN_EOF` (2, a read returned
//! 0 bytes or failed: EIO once the child is gone), and for `pty_drain_wait`
//! `DRAIN_TIMEOUT` (3, nothing readable within `timeout_ms`; negative waits
//! without a limit) and `DRAIN_WOKEN` (4, `wake_fd` readable, checked before
//! `fd`; nothing read). The GIL is released for the whole wait and loop.
//! `fd` must be non-blocking. A failing `poll` raises `OSError`.

use conui_core::drain::{self, Stop, Wait};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

type Out<'py> = (Bound<'py, PyBytes>, u8, usize);

fn out(py: Python<'_>, d: drain::Drained) -> Out<'_> {
    (PyBytes::new(py, &d.data), d.stop as u8, d.reads)
}

/// Read the non-blocking `fd` until EAGAIN, end of file or `budget` bytes.
#[pyfunction]
#[pyo3(signature = (fd, budget, chunk=65536))]
pub fn pty_drain(py: Python<'_>, fd: i32, budget: usize, chunk: usize) -> Out<'_> {
    let d = py.detach(|| drain::drain_fd(fd, budget, chunk));
    out(py, d)
}

/// Wait up to `timeout_ms` for `fd` or `wake_fd` (-1: none) to be readable,
/// then drain `fd` as `pty_drain` does.
#[pyfunction]
#[pyo3(signature = (fd, wake_fd, timeout_ms, budget, chunk=65536))]
pub fn pty_drain_wait(py: Python<'_>, fd: i32, wake_fd: i32, timeout_ms: i32, budget: usize, chunk: usize) -> PyResult<Out<'_>> {
    let r = py.detach(|| match drain::wait_fd(fd, wake_fd, timeout_ms) {
        Ok(Wait::Ready) => Ok(drain::drain_fd(fd, budget, chunk)),
        Ok(Wait::Woken) => Ok(drain::Drained { data: Vec::new(), stop: Stop::Woken, reads: 0, errno: 0 }),
        Ok(Wait::Timeout) => Ok(drain::Drained { data: Vec::new(), stop: Stop::Timeout, reads: 0, errno: 0 }),
        Err(e) => Err(e),
    });
    Ok(out(py, r?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pty_drain, m)?)?;
    m.add_function(wrap_pyfunction!(pty_drain_wait, m)?)?;
    m.add("DRAIN_AGAIN", Stop::Again as u8)?;
    m.add("DRAIN_BUDGET", Stop::Budget as u8)?;
    m.add("DRAIN_EOF", Stop::Eof as u8)?;
    m.add("DRAIN_TIMEOUT", Stop::Timeout as u8)?;
    m.add("DRAIN_WOKEN", Stop::Woken as u8)?;
    Ok(())
}

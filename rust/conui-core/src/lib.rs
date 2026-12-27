//! Pure-Rust kernels of `console_ui`.
//!
//! Nothing in this crate knows about Python. The PyO3 bindings live in
//! `conui-py`, which converts Python objects at the boundary and calls in
//! here. Keeping the logic Python-free lets `cargo test` cover it directly.

pub mod colour;
pub mod diff;
pub mod drain;
pub mod gfx;
pub mod image;
pub mod settle;
pub mod syntax;
pub mod vt;
pub mod width;
pub mod wire;

/// Version of the kernel interface that `console_ui/_accel.py` expects.
/// Bump it whenever a kernel's signature or semantics change, together with
/// `CORE_ABI` in `console_ui/_accel.py`.
pub const CORE_ABI: u32 = 6;

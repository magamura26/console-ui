//! A named pipe of this machine that only the user of this process can open:
//! the channel a helper of ssh asks its questions over (`askpass.rs`).
//!
//! The name is `\\.\pipe\<name>`: the pipes of this machine, never a path
//! with a server in it (`create` refuses any other form). What makes the
//! pipe private (Microsoft Learn, "CreateNamedPipeW" and "Named Pipe
//! Security and Access Rights"):
//!
//! * its security descriptor names the user of this process as the owner
//!   and gives him, and nobody else, access (`rights::user_alone`); without
//!   one the system's default would let everyone read;
//! * `FILE_FLAG_FIRST_PIPE_INSTANCE`: the call fails when a pipe of that
//!   name is there already, so nobody can have made it first and wait for
//!   the helper;
//! * one instance at the most, so nobody adds a second one beside it;
//! * `PIPE_REJECT_REMOTE_CLIENTS`: no client of another machine.

use std::fs::File;
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle};

use windows_sys::Win32::Foundation::{GetLastError, ERROR_PIPE_CONNECTED, HANDLE, INVALID_HANDLE_VALUE};
use windows_sys::Win32::Security::SECURITY_ATTRIBUTES;
use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_ACCESS_DUPLEX};
use windows_sys::Win32::System::Pipes::{ConnectNamedPipe, CreateNamedPipeW, DisconnectNamedPipe, PIPE_READMODE_BYTE, PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE, PIPE_WAIT};
use windows_sys::Win32::System::IO::CancelIoEx;

use crate::text::Text;

/// The start of the name of every pipe: those of this machine.
pub const LOCAL: &str = r"\\.\pipe\";

/// Makes the pipe `name` (module text) and returns its server end, which
/// reads and writes like a file once a client is there (`connect`).
pub fn create(name: &Text) -> io::Result<File> {
    let plain = name.to_str().and_then(|n| n.strip_prefix(LOCAL)).is_some_and(|rest| !rest.is_empty() && rest.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-'));
    if !plain {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let descriptor = super::rights::user_alone()?;
    let attributes = SECURITY_ATTRIBUTES { nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32, lpSecurityDescriptor: descriptor.as_ptr().cast_mut().cast(), bInheritHandle: 0 };
    let mut wide = name.to_wide();
    wide.push(0);
    // SAFETY: `wide` ends with a NUL; `attributes` and the descriptor it
    // points to are whole and live until the call returns.
    let handle = unsafe {
        CreateNamedPipeW(
            wide.as_ptr(),
            PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1,
            4096,
            4096,
            0,
            &attributes,
        )
    };
    if handle == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the handle is a new one that nothing else owns.
    Ok(unsafe { File::from_raw_handle(handle as _) })
}

/// Waits until a client has opened the pipe. Another thread ends the wait
/// with `cancel`, or by opening the pipe.
pub fn connect(pipe: &File) -> io::Result<()> {
    // SAFETY: the handle is open for as long as `pipe` is borrowed; without
    // an OVERLAPPED the call returns when a client is there.
    if unsafe { ConnectNamedPipe(pipe.as_raw_handle() as HANDLE, std::ptr::null_mut()) } != 0 {
        return Ok(());
    }
    // SAFETY: the call takes nothing.
    match unsafe { GetLastError() } {
        // (the client came before the call)
        ERROR_PIPE_CONNECTED => Ok(()),
        code => Err(io::Error::from_raw_os_error(code as i32)),
    }
}

/// Lets the client go: the pipe can take the next one.
pub fn disconnect(pipe: &File) -> io::Result<()> {
    // SAFETY: the handle is open for as long as `pipe` is borrowed.
    if unsafe { DisconnectNamedPipe(pipe.as_raw_handle() as HANDLE) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Ends the call another thread waits in with this pipe (Microsoft Learn,
/// "CancelIoEx": all requests of the process for the handle, whoever made
/// them). Nothing waits: nothing happens.
pub fn cancel(pipe: &File) {
    // SAFETY: the handle is open for as long as `pipe` is borrowed; a NULL
    // OVERLAPPED means every request.
    unsafe { CancelIoEx(pipe.as_raw_handle() as HANDLE, std::ptr::null()) };
}

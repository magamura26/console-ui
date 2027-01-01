//! The binding of the FTP sessions (`connav_core::ftp`). A file of such a
//! server is `ftp:<site>/<path>`. Only the start is here: `sftp_state`,
//! `sftp_question`, `sftp_answer`, `sftp_close` and `sftp_sites` are for the
//! sessions of every kind. The rules of the boundary are at the top of `lib.rs`.
//!
//! ```text
//! ftp_open(engine, site, host, user, *, port=None, tls="explicit",
//!          passive=True, start=None, timeout=30.0, pin=None, password=None,
//!          save=False, saved=True) -> (version, extensions, home, start)
//!     connects to `host` and signs in. Starts no program. Blocks until the
//!     session is open; `timeout` is for each step, and a question that waits
//!     for the user has no limit. version: 0. extensions: what the server says
//!     it has (FEAT), and ("connection", "tls" or "plain"). home, start,
//!     password, save, saved: as for `sftp_open`.
//!     tls: "explicit": TLS after AUTH TLS, before anything else is sent, and
//!     no way back. "none": the password and all files cross the network as
//!     they are. "implicit" is `unsupported`.
//!     passive: ConNAV connects for the data; False: the server does.
//!     pin: None, or the SHA-256 of the certificate the user has taken for this
//!     host and port, 64 hex digits. With None he is asked: a question of the
//!     kind "certificate", whose text has five lines: the SHA-256, the subject,
//!     the issuer, the first and the last day (empty where it cannot be read).
//!     The answer is "yes", or none. Nothing was sent over TLS by then, and the
//!     connection is closed; a yes makes a new one that takes this certificate
//!     only. Who asks keeps the SHA-256 as the pin of the next time.
//!     The question "password" has the words of the server, and "unlock" is as
//!     for `sftp_open`. Errors:
//!       ftp-certificate  the server shows another certificate than `pin`;
//!                      `detail` is the SHA-256 of that one and nothing else
//!       sftp-password  the password was not taken; `reason` is "saved" or
//!                      "typed"
//!       cancelled      a question got no answer
//!       timed-out, not-connected, protocol   `detail` says what
//!       unsupported    no TLS there, or it does not protect the data
//!       exists, invalid-name, invalid-argument   as for `sftp_open`
//! ftp_check(host, user, port=None, tls="explicit")
//!     raises what `ftp_open` would for these fields. Starts nothing.
//! ftp_item(host, user, port=None) -> None | str
//!     the name of the password in the secret store,
//!     `ftp-password:<user>@<host>[:<port>]`.
//! ```

use std::ffi::OsString;
use std::time::Duration;

use pyo3::prelude::*;

use connav_core::ftp::{Options, Tls};

use crate::secrets::secret_in;
use crate::{invalid, number, raise, text_in, text_out};

type OpenedOut<'py> = (u32, Vec<(String, String)>, Bound<'py, PyAny>, Bound<'py, PyAny>);

fn tls_in(word: &str) -> PyResult<Tls> {
    match word {
        "none" => Ok(Tls::Plain),
        "explicit" => Ok(Tls::Explicit),
        "implicit" => Ok(Tls::Implicit),
        _ => Err(invalid("tls: \"none\", \"explicit\" or \"implicit\"")),
    }
}

fn options_in(host: OsString, user: OsString, port: Option<Bound<'_, PyAny>>, tls: &str) -> PyResult<Options> {
    let port = port.as_ref().map(number::<u32>).transpose()?;
    let mut options = Options::new("", port, "", tls_in(tls)?);
    (options.host, options.user) = (text_in(host), text_in(user));
    Ok(options)
}

fn pin_in(said: &str) -> PyResult<[u8; 32]> {
    let bad = || invalid("pin: None or the SHA-256 of a certificate, 64 hex digits");
    if said.len() != 64 || !said.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err(bad());
    }
    let mut pin = [0u8; 32];
    for (i, byte) in pin.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&said[2 * i..2 * i + 2], 16).map_err(|_| bad())?;
    }
    Ok(pin)
}

#[pyfunction]
#[pyo3(signature = (engine, site, host, user, *, port=None, tls="explicit", passive=true, start=None, timeout=30.0, pin=None, password=None, save=false, saved=true))]
#[allow(clippy::too_many_arguments)]
fn ftp_open<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    site: OsString,
    host: OsString,
    user: OsString,
    port: Option<Bound<'py, PyAny>>,
    tls: &str,
    passive: bool,
    start: Option<OsString>,
    timeout: f64,
    pin: Option<&str>,
    password: Option<Bound<'py, PyAny>>,
    save: bool,
    saved: bool,
) -> PyResult<OpenedOut<'py>> {
    if !(timeout.is_finite() && timeout > 0.0 && timeout <= 86_400.0) {
        return Err(invalid("timeout: seconds, more than 0 and a day at the most"));
    }
    let options = Options {
        passive,
        start: start.map(text_in),
        timeout: Duration::from_secs_f64(timeout),
        pin: pin.map(pin_in).transpose()?,
        password: password.as_ref().map(|given| secret_in(given, "password")).transpose()?,
        save,
        saved,
        ..options_in(host, user, port, tls)?
    };
    let site = text_in(site);
    let engine = &engine.get().inner;
    let opened = py.detach(|| engine.sftp.open_ftp(&site, &options)).map_err(raise)?;
    Ok((opened.version, opened.extensions, text_out(py, &opened.home)?, text_out(py, &opened.start)?))
}

#[pyfunction]
#[pyo3(signature = (host, user, port=None, tls="explicit"))]
fn ftp_check(host: OsString, user: OsString, port: Option<Bound<'_, PyAny>>, tls: &str) -> PyResult<()> {
    options_in(host, user, port, tls)?.check().map_err(raise)
}

#[pyfunction]
#[pyo3(signature = (host, user, port=None))]
fn ftp_item(host: OsString, user: OsString, port: Option<Bound<'_, PyAny>>) -> PyResult<Option<String>> {
    let options = options_in(host, user, port, "explicit")?;
    options.check().map_err(raise)?;
    Ok(options.item())
}

/// Adds this file's functions to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FTP_WRONG_CERTIFICATE", connav_core::ftp::WRONG_CERTIFICATE)?;
    m.add_function(wrap_pyfunction!(ftp_open, m)?)?;
    m.add_function(wrap_pyfunction!(ftp_check, m)?)?;
    m.add_function(wrap_pyfunction!(ftp_item, m)?)?;
    Ok(())
}

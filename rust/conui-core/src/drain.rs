//! PTY drain: the read loop behind `conmux/host.py` `LocalPtyHost._drain`
//! and `_Reader.run` (U5.5).
//!
//! A PTY master hands out about 1.5 kB per read in a flood, so 100 MB is
//! about 70 000 reads. Done from Python, every read releases and retakes the
//! GIL. Here the whole loop runs once per call, without the GIL (the
//! binding detaches around it), and returns one buffer.
//!
//! The loop reads until the descriptor has nothing more (EAGAIN), until end
//! of file (a read of 0 bytes, or any error other than EAGAIN / EINTR, which
//! for a PTY master is EIO once no process holds the slave), or until
//! `budget` bytes were read. EINTR is retried. Each read asks for at most
//! `chunk` bytes and never for more than what is left of the budget, exactly
//! as the Python loop does.
//!
//! `drain_with` holds the loop over any reader (tested here with scripted
//! reads); `drain_fd` and `wait_fd` are the Unix descriptor versions.

use std::io;
use std::mem::MaybeUninit;

/// Why a drain stopped. The values are the `state` the binding returns.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stop {
    /// The descriptor had nothing more to read (EAGAIN / EWOULDBLOCK).
    Again = 0,
    /// `budget` bytes were read.
    Budget = 1,
    /// End of file: a read returned 0 bytes or failed (EIO and the rest).
    Eof = 2,
    /// `drain_wait` only: nothing became readable before the timeout.
    Timeout = 3,
    /// `drain_wait` only: the wake descriptor became readable; nothing read.
    Woken = 4,
}

/// The result of one drain.
#[derive(Debug)]
pub struct Drained {
    /// Everything read, in order.
    pub data: Vec<u8>,
    pub stop: Stop,
    /// Reads that returned data (the Python loop's `len(parts)`).
    pub reads: usize,
    /// The errno of the failed read that ended the drain as `Eof`, else 0.
    pub errno: i32,
}

/// Run the drain loop over `read`, which fills a prefix of the slice it is
/// given and returns its length (`Ok(0)` is end of file). It must not
/// return more than the slice's length.
pub fn drain_with<R>(mut read: R, budget: usize, chunk: usize) -> Drained
where
    R: FnMut(&mut [MaybeUninit<u8>]) -> io::Result<usize>,
{
    let chunk = chunk.max(1);
    let mut data: Vec<u8> = Vec::with_capacity(chunk.min(budget));
    let mut reads = 0;
    let mut errno = 0;
    let stop = loop {
        let n = data.len();
        if n >= budget {
            break Stop::Budget;
        }
        let want = chunk.min(budget - n);
        data.reserve(want);
        let spare = &mut data.spare_capacity_mut()[..want];
        match read(spare) {
            Ok(0) => break Stop::Eof,
            Ok(k) => {
                assert!(k <= want, "reader returned more than it was given room for");
                // SAFETY: the reader initialised the first k bytes of the
                // spare capacity, and k <= want <= capacity - n.
                unsafe { data.set_len(n + k) };
                reads += 1;
            }
            Err(e) => match e.kind() {
                io::ErrorKind::WouldBlock => break Stop::Again,
                io::ErrorKind::Interrupted => continue,
                _ => {
                    errno = e.raw_os_error().unwrap_or(0);
                    break Stop::Eof;
                }
            },
        }
    };
    Drained { data, stop, reads, errno }
}

#[cfg(unix)]
pub use self::unix::{drain_fd, wait_fd, Wait};

#[cfg(unix)]
mod unix {
    use super::{drain_with, Drained};
    use std::io;
    use std::os::unix::io::RawFd;
    use std::time::{Duration, Instant};

    /// Drain the non-blocking descriptor `fd` (see the module text).
    pub fn drain_fd(fd: RawFd, budget: usize, chunk: usize) -> Drained {
        drain_with(
            |buf| {
                // SAFETY: buf is writable for buf.len() bytes; read(2) writes
                // at most that many and returns how many it wrote.
                let r = unsafe { libc::read(fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len()) };
                if r < 0 {
                    Err(io::Error::last_os_error())
                } else {
                    Ok(r as usize)
                }
            },
            budget,
            chunk,
        )
    }

    /// What `wait_fd` saw.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub enum Wait {
        /// `fd` is readable, at end of file or in error: drain it.
        Ready,
        /// `wake_fd` is readable (it wins over `fd`).
        Woken,
        /// Neither before the timeout.
        Timeout,
    }

    /// `poll(2)` on `fd` and, if it is not negative, `wake_fd`, for input,
    /// up to `timeout_ms` milliseconds (negative: no limit). EINTR is
    /// retried with what is left of the timeout.
    pub fn wait_fd(fd: RawFd, wake_fd: RawFd, timeout_ms: i32) -> io::Result<Wait> {
        let mut fds = [
            libc::pollfd { fd, events: libc::POLLIN, revents: 0 },
            libc::pollfd { fd: wake_fd, events: libc::POLLIN, revents: 0 },
        ];
        let nfds: libc::nfds_t = if wake_fd >= 0 { 2 } else { 1 };
        let end = if timeout_ms >= 0 {
            Some(Instant::now() + Duration::from_millis(timeout_ms as u64))
        } else {
            None
        };
        let mut left = timeout_ms;
        loop {
            // SAFETY: fds holds nfds valid pollfd entries.
            let r = unsafe { libc::poll(fds.as_mut_ptr(), nfds, left) };
            if r >= 0 {
                break;
            }
            let e = io::Error::last_os_error();
            if e.kind() != io::ErrorKind::Interrupted {
                return Err(e);
            }
            if let Some(end) = end {
                let now = Instant::now();
                left = if now >= end {
                    0
                } else {
                    // round up: a wait never ends before its limit
                    let us = (end - now).as_micros();
                    us.div_ceil(1000).min(i32::MAX as u128) as i32
                };
            }
        }
        if nfds == 2 && fds[1].revents != 0 {
            Ok(Wait::Woken)
        } else if fds[0].revents != 0 {
            Ok(Wait::Ready)
        } else {
            Ok(Wait::Timeout)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;

    /// What a scripted read does.
    enum Step {
        Data(Vec<u8>),
        Err(io::ErrorKind),
        Os(i32),
    }

    /// A reader that plays `steps` in order (EAGAIN when they run out) and
    /// records the room it was given each time.
    fn scripted(steps: Vec<Step>) -> (impl FnMut(&mut [MaybeUninit<u8>]) -> io::Result<usize>, std::rc::Rc<std::cell::RefCell<Vec<usize>>>) {
        let asked = std::rc::Rc::new(std::cell::RefCell::new(Vec::new()));
        let log = asked.clone();
        let mut q: VecDeque<Step> = steps.into();
        let f = move |buf: &mut [MaybeUninit<u8>]| -> io::Result<usize> {
            log.borrow_mut().push(buf.len());
            match q.pop_front() {
                None => Err(io::ErrorKind::WouldBlock.into()),
                Some(Step::Err(k)) => Err(k.into()),
                Some(Step::Os(e)) => Err(io::Error::from_raw_os_error(e)),
                Some(Step::Data(mut d)) => {
                    if d.len() > buf.len() {
                        // a short read: the rest comes next time
                        let rest = d.split_off(buf.len());
                        q.push_front(Step::Data(rest));
                    }
                    for (i, b) in d.iter().enumerate() {
                        buf[i].write(*b);
                    }
                    Ok(d.len())
                }
            }
        };
        (f, asked)
    }

    fn bytes(n: usize, seed: u8) -> Vec<u8> {
        (0..n).map(|i| (i as u8).wrapping_mul(31).wrapping_add(seed)).collect()
    }

    #[test]
    fn stops_on_eagain_with_everything_in_order() {
        let (a, b, c) = (bytes(1500, 1), bytes(51, 2), bytes(4096, 3));
        let (r, _) = scripted(vec![Step::Data(a.clone()), Step::Data(b.clone()), Step::Data(c.clone())]);
        let d = drain_with(r, 1 << 20, 65536);
        assert_eq!(d.stop, Stop::Again);
        assert_eq!(d.reads, 3);
        assert_eq!(d.data, [a, b, c].concat());
        assert_eq!(d.errno, 0);
    }

    #[test]
    fn nothing_to_read() {
        let (r, asked) = scripted(vec![]);
        let d = drain_with(r, 65536, 65536);
        assert_eq!((d.stop, d.reads, d.data.len()), (Stop::Again, 0, 0));
        assert_eq!(*asked.borrow(), vec![65536]);
    }

    #[test]
    fn eof_on_zero_read_keeps_what_came_before() {
        let a = bytes(700, 4);
        let (r, _) = scripted(vec![Step::Data(a.clone()), Step::Data(vec![]), Step::Data(bytes(9, 5))]);
        let d = drain_with(r, 1 << 20, 65536);
        assert_eq!(d.stop, Stop::Eof);
        assert_eq!(d.data, a);
        assert_eq!(d.reads, 1);
    }

    #[test]
    fn eio_is_end_of_file_with_its_errno() {
        let a = bytes(300, 6);
        let (r, _) = scripted(vec![Step::Data(a.clone()), Step::Os(5)]);
        let d = drain_with(r, 1 << 20, 65536);
        assert_eq!((d.stop, d.errno), (Stop::Eof, 5));
        assert_eq!(d.data, a);
    }

    #[test]
    fn eintr_is_retried() {
        let (a, b) = (bytes(10, 7), bytes(20, 8));
        let (r, _) = scripted(vec![
            Step::Err(io::ErrorKind::Interrupted),
            Step::Data(a.clone()),
            Step::Err(io::ErrorKind::Interrupted),
            Step::Data(b.clone()),
        ]);
        let d = drain_with(r, 1 << 20, 65536);
        assert_eq!(d.stop, Stop::Again);
        assert_eq!(d.data, [a, b].concat());
        assert_eq!(d.reads, 2);
    }

    #[test]
    fn budget_caps_the_last_read_and_stops() {
        // 3 reads of up to 4 kB against a budget of 10 kB: the third read is
        // asked for 2 kB only, and the drain stops without a fourth read
        let src = bytes(50_000, 9);
        let (r, asked) = scripted(vec![Step::Data(src.clone())]);
        let d = drain_with(r, 10_000, 4096);
        assert_eq!(d.stop, Stop::Budget);
        assert_eq!(d.data, src[..10_000].to_vec());
        assert_eq!(d.reads, 3);
        assert_eq!(*asked.borrow(), vec![4096, 4096, 10_000 - 8192]);
    }

    #[test]
    fn budget_reached_exactly_by_a_full_read() {
        let src = bytes(8192, 10);
        let (r, asked) = scripted(vec![Step::Data(src.clone()), Step::Data(bytes(5, 11))]);
        let d = drain_with(r, 8192, 8192);
        assert_eq!((d.stop, d.reads), (Stop::Budget, 1));
        assert_eq!(d.data, src);
        assert_eq!(asked.borrow().len(), 1);
    }

    #[test]
    fn zero_budget_reads_nothing() {
        let (r, asked) = scripted(vec![Step::Data(bytes(5, 12))]);
        let d = drain_with(r, 0, 65536);
        assert_eq!((d.stop, d.reads, d.data.len()), (Stop::Budget, 0, 0));
        assert!(asked.borrow().is_empty());
    }

    #[test]
    fn many_small_reads_like_yes() {
        // `yes` in a pane: 51-byte reads; the result is their concatenation
        let mut steps = vec![];
        let mut want = vec![];
        for i in 0..5000 {
            let b = bytes(51, i as u8);
            want.extend_from_slice(&b);
            steps.push(Step::Data(b));
        }
        let (r, _) = scripted(steps);
        let d = drain_with(r, 1 << 20, 65536);
        assert_eq!((d.stop, d.reads), (Stop::Again, 5000));
        assert_eq!(d.data, want);
    }

    #[cfg(unix)]
    mod fds {
        use super::super::*;
        use std::io::Write;
        use std::os::unix::io::AsRawFd;
        use std::os::unix::net::UnixStream;

        fn pair() -> (UnixStream, UnixStream) {
            let (a, b) = UnixStream::pair().unwrap();
            a.set_nonblocking(true).unwrap();
            (a, b)
        }

        #[test]
        fn socket_eagain_then_eof() {
            let (a, mut b) = pair();
            let d = drain_fd(a.as_raw_fd(), 1 << 20, 65536);
            assert_eq!((d.stop, d.reads), (Stop::Again, 0));
            let msg: Vec<u8> = (0..100_000u32).map(|i| i as u8).collect();
            b.write_all(&msg[..50_000]).unwrap();
            let d = drain_fd(a.as_raw_fd(), 1 << 20, 65536);
            assert_eq!(d.stop, Stop::Again);
            assert_eq!(d.data, msg[..50_000].to_vec());
            b.write_all(&msg[50_000..]).unwrap();
            drop(b);
            let d = drain_fd(a.as_raw_fd(), 1 << 20, 65536);
            assert_eq!(d.stop, Stop::Eof);
            assert_eq!(d.data, msg[50_000..].to_vec());
        }

        #[test]
        fn socket_budget() {
            let (a, mut b) = pair();
            b.write_all(&[7u8; 30_000]).unwrap();
            let d = drain_fd(a.as_raw_fd(), 10_000, 4096);
            assert_eq!((d.stop, d.data.len()), (Stop::Budget, 10_000));
            let d = drain_fd(a.as_raw_fd(), 1 << 20, 4096);
            assert_eq!((d.stop, d.data.len()), (Stop::Again, 20_000));
        }

        #[test]
        fn bad_fd_is_eof_with_ebadf() {
            let d = drain_fd(-1, 100, 100);
            assert_eq!((d.stop, d.errno), (Stop::Eof, libc::EBADF));
        }

        #[test]
        fn wait_timeout_ready_woken() {
            let (a, mut b) = pair();
            let (w, mut wb) = pair();
            let t = std::time::Instant::now();
            assert_eq!(wait_fd(a.as_raw_fd(), w.as_raw_fd(), 30).unwrap(), Wait::Timeout);
            assert!(t.elapsed() >= std::time::Duration::from_millis(29));
            b.write_all(b"x").unwrap();
            assert_eq!(wait_fd(a.as_raw_fd(), w.as_raw_fd(), 1000).unwrap(), Wait::Ready);
            assert_eq!(wait_fd(a.as_raw_fd(), -1, 0).unwrap(), Wait::Ready);
            wb.write_all(b"w").unwrap();
            // the wake fd wins even while data is waiting
            assert_eq!(wait_fd(a.as_raw_fd(), w.as_raw_fd(), 1000).unwrap(), Wait::Woken);
            drop(b);
            let (a2, b2) = pair();
            drop(b2);
            // end of file is readable
            assert_eq!(wait_fd(a2.as_raw_fd(), -1, 1000).unwrap(), Wait::Ready);
        }

        /// A real PTY: output, then EIO once the slave is closed.
        #[cfg(target_os = "linux")]
        #[test]
        fn pty_eio_after_the_slave_closes() {
            unsafe {
                let m = libc::posix_openpt(libc::O_RDWR | libc::O_NOCTTY | libc::O_NONBLOCK);
                assert!(m >= 0);
                assert_eq!(libc::grantpt(m), 0);
                assert_eq!(libc::unlockpt(m), 0);
                let mut name = [0 as libc::c_char; 128];
                assert_eq!(libc::ptsname_r(m, name.as_mut_ptr(), name.len()), 0);
                let s = libc::open(name.as_ptr(), libc::O_RDWR | libc::O_NOCTTY);
                assert!(s >= 0);
                // raw mode on the slave: no \n -> \r\n, no echo
                let mut t: libc::termios = std::mem::zeroed();
                assert_eq!(libc::tcgetattr(s, &mut t), 0);
                libc::cfmakeraw(&mut t);
                assert_eq!(libc::tcsetattr(s, libc::TCSANOW, &t), 0);
                let d = drain_fd(m, 1 << 20, 65536);
                assert_eq!((d.stop, d.reads), (Stop::Again, 0));
                let msg: Vec<u8> = (0..3000u32).map(|i| b'a' + (i % 26) as u8).collect();
                assert_eq!(libc::write(s, msg.as_ptr() as *const libc::c_void, msg.len()), msg.len() as isize);
                assert_eq!(wait_fd(m, -1, 1000).unwrap(), Wait::Ready);
                libc::close(s);
                let mut got = vec![];
                let mut last = Stop::Again;
                for _ in 0..100 {
                    let d = drain_fd(m, 1 << 20, 65536);
                    got.extend_from_slice(&d.data);
                    last = d.stop;
                    if last == Stop::Eof {
                        assert_eq!(d.errno, libc::EIO);
                        break;
                    }
                    wait_fd(m, -1, 100).unwrap();
                }
                assert_eq!(last, Stop::Eof);
                assert_eq!(got, msg);
                libc::close(m);
            }
        }
    }
}

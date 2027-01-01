//! The job an ssh of the engine runs in (`sshproc.rs`), with everything it
//! starts: the second ssh of a `ProxyJump` or a `ProxyCommand`, and the
//! helpers that bring their questions (`askpass.rs`).
//!
//! The ssh is started suspended, put into the job and then let run, so that
//! it can start nothing outside. The handle of the job is inherited by nobody
//! and closed with the `Job`, and with the last handle the system ends every
//! process in the job (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`): nothing of a
//! login outlives a ConNAV that dies. `let_go` takes that back, for the end of
//! a session that was open.
//!
//! No process can be started outside the job: it does not allow it
//! (`JOB_OBJECT_LIMIT_BREAKAWAY_OK` is not set). A program built for Cygwin or
//! MSYS2, as the ssh of Git for Windows is, asks its job, and starts everything
//! outside when that is allowed: the second ssh and the helpers would be out of
//! reach. Where it is not allowed such a program starts them inside. One that
//! asks for a start outside (`CREATE_BREAKAWAY_FROM_JOB`) and did not look gets
//! "access denied" for it. That a job around this one allows it changes
//! nothing: the innermost job decides.
//!
//! This process can be in a job itself. A job inside a job works from Windows 8
//! on (Microsoft Learn, "Nested Jobs"), which is older than what the standard
//! library runs on. Where Windows refuses it all the same, `hold` fails, and no
//! ssh runs.
//!
//! The end (`end_all`). An ssh whose helper ends without an answer goes on
//! with an empty one, and `TerminateJobObject` names no order in which the
//! processes end. So no process that is not the helper may run when a helper
//! goes. The console counts as a helper here: the ssh has one without a window
//! (`CREATE_NO_WINDOW`), its `conhost.exe` is in the job, and when that ends
//! the programs of the console are ended, a helper perhaps before its ssh:
//!
//! 1. the processes of the job are listed and opened. A handle keeps the
//!    process it was opened for, whatever becomes of the number; one that is
//!    not in the job (`IsProcessInJob`: the number was given to another) is
//!    left alone;
//! 2. each one whose image is not the helper, and not the `conhost.exe` of the
//!    system folder, is ended and waited for, the oldest first. A process is
//!    older than what it started, so also one that stands between an ssh and
//!    its helper goes after that ssh, and so does a helper whose path is not
//!    recognised;
//! 3. that is done again until the list has none but those two. What was born
//!    after a list was taken is in the next one. A helper starts nothing, and
//!    the console of a process nothing either, so after the last list nothing
//!    is born. (A `conhost.exe` that somebody started by hand can start one
//!    program. That one is in the job too, and the next step ends it);
//! 4. the job is terminated, which ends the helpers, the console, and what
//!    could not be opened.
//!
//! All of it has one deadline. When that is over the job is terminated at once.
//!
//! No path is looked up on a disk here: that has no deadline, and the program
//! of a process can be on a share that nobody typed or picked. The paths are
//! compared as texts (`Program`).

use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::os::windows::process::ChildExt;
use std::path::{Path, PathBuf};
use std::process::Child;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{ERROR_MORE_DATA, FILETIME, HANDLE};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, IsProcessInJob, JobObjectBasicProcessIdList, JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject, TerminateJobObject,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, QueryFullProcessImageNameW, ResumeThread, TerminateProcess, WaitForSingleObject, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE,
};

/// Processes that one list has room for. When there are more, the next list
/// has them.
const LISTED_MOST: usize = 1024;
/// Characters of the path of an image: what a path can have at the most.
const PATH_MOST: usize = 32 * 1024;
/// The exit status of a process that is ended here, as `Child::kill` has it.
const ENDED: u32 = 1;

/// `JOBOBJECT_BASIC_PROCESS_ID_LIST` with room.
#[repr(C)]
struct List {
    assigned: u32,
    listed: u32,
    ids: [usize; LISTED_MOST],
}

/// The path of a program, to compare the images of processes with.
pub struct Program(Vec<String>);

impl Program {
    /// Looks the path up on its disk, once: the system can say the path of an
    /// image with links and short names resolved.
    pub fn new(path: &Path) -> Program {
        let mut forms = vec![plain(path)];
        forms.extend(std::fs::canonicalize(path).ok().map(|path| plain(&path)).filter(|other| *other != forms[0]));
        Program(forms)
    }

    /// Looks nothing up.
    fn is(&self, image: &Path) -> bool {
        self.0.contains(&plain(image))
    }
}

/// A process of the job.
struct Member {
    process: OwnedHandle,
    /// When it was made, in the units of the system.
    born: u64,
    /// The full path of its program; None: the system did not say.
    image: Option<PathBuf>,
}

impl Member {
    /// Waits until the process has ended, or until `until`.
    fn wait(&self, until: Instant) {
        let left = until.saturating_duration_since(Instant::now()).as_millis() as u32;
        // SAFETY: the handle is open for as long as `self` lives.
        unsafe { WaitForSingleObject(raw(&self.process), left) };
    }
}

/// See the module text.
pub struct Job(OwnedHandle);

#[cfg(test)]
thread_local! {
    /// The step that fails for this thread: "new", "hold" or "resume".
    pub static REFUSE: std::cell::Cell<&'static str> = const { std::cell::Cell::new("") };
}

/// Is the step to fail? (Only a test says so.)
fn refused(step: &str) -> io::Result<()> {
    #[cfg(test)]
    if REFUSE.get() == step {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let _ = step;
    Ok(())
}

fn done(result: i32) -> io::Result<()> {
    if result == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn raw(handle: &impl AsRawHandle) -> HANDLE {
    handle.as_raw_handle() as HANDLE
}

/// Lets a child run that was started suspended. A failure leaves it as it is.
pub fn resume(child: &Child) -> io::Result<()> {
    refused("resume")?;
    // SAFETY: the handle is open for as long as `child` is borrowed.
    if unsafe { ResumeThread(child.main_thread_handle().as_raw_handle() as HANDLE) } == u32::MAX {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

impl Job {
    /// A new job, with no process in it.
    pub fn new() -> io::Result<Job> {
        refused("new")?;
        // SAFETY: both arguments may be NULL: a handle nobody inherits, and a
        // job without a name, which nobody else can open.
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: the handle is a new one that nothing else owns.
        let job = Job(unsafe { OwnedHandle::from_raw_handle(handle as _) });
        job.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)?;
        Ok(job)
    }

    fn limit(&self, flags: JOB_OBJECT_LIMIT) -> io::Result<()> {
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = flags;
        // SAFETY: the handle is open; `limits` is whole, and its size is given.
        done(unsafe { SetInformationJobObject(raw(&self.0), JobObjectExtendedLimitInformation, (&raw const limits).cast(), std::mem::size_of_val(&limits) as u32) })
    }

    /// Puts a child into the job: it, and whatever it starts from now on.
    pub fn hold(&self, child: &Child) -> io::Result<()> {
        refused("hold")?;
        // SAFETY: both handles are open for as long as they are borrowed.
        done(unsafe { AssignProcessToJobObject(raw(&self.0), raw(child)) })
    }

    /// The end of the job does not end what is in it any more.
    pub fn let_go(&self) -> io::Result<()> {
        self.limit(0)
    }

    /// The consoles in the job.
    #[cfg(test)]
    pub fn consoles(&self) -> Vec<tests::Watched> {
        let console = console().unwrap();
        let ids = self.list().unwrap();
        ids.into_iter().filter(|id| self.member(*id).is_some_and(|member| console.is(member.image.as_deref().unwrap()))).map(tests::Watched::new).collect()
    }

    /// The job as it must not be: a process can be started outside.
    #[cfg(test)]
    pub fn with_a_way_out(&self) {
        self.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | windows_sys::Win32::System::JobObjects::JOB_OBJECT_LIMIT_BREAKAWAY_OK).unwrap();
    }

    /// The numbers of the processes that are in the job now.
    fn list(&self) -> io::Result<Vec<u32>> {
        let mut list = Box::new(List { assigned: 0, listed: 0, ids: [0; LISTED_MOST] });
        // SAFETY: the handle is open; `list` has the form the call fills, and
        // its size is given.
        let result = done(unsafe { QueryInformationJobObject(raw(&self.0), JobObjectBasicProcessIdList, (&raw mut *list).cast(), std::mem::size_of::<List>() as u32, std::ptr::null_mut()) });
        match result {
            Err(e) if e.raw_os_error() != Some(ERROR_MORE_DATA as i32) => Err(e),
            _ => Ok(list.ids[..LISTED_MOST.min(list.listed as usize)].iter().map(|id| *id as u32).collect()),
        }
    }

    /// The process `id`, when it can be opened and is one of the job.
    fn member(&self, id: u32) -> Option<Member> {
        // SAFETY: the call takes numbers alone.
        let handle = unsafe { OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, id) };
        if handle.is_null() {
            return None;
        }
        // SAFETY: the handle is a new one that nothing else owns.
        let process = unsafe { OwnedHandle::from_raw_handle(handle as _) };
        let mut inside = 0;
        // SAFETY: both handles are open; `inside` is valid for the call.
        done(unsafe { IsProcessInJob(raw(&process), raw(&self.0), &mut inside) }).ok().filter(|()| inside != 0)?;
        let mut times = [FILETIME::default(); 4];
        let [made, ended, kernel, user] = &mut times;
        // SAFETY: the handle is open; the four are valid for the call. (When it
        // fails they are zero: that one goes first.)
        unsafe { GetProcessTimes(raw(&process), made, ended, kernel, user) };
        let born = u64::from(times[0].dwHighDateTime) << 32 | u64::from(times[0].dwLowDateTime);
        let mut path = vec![0u16; PATH_MOST];
        let mut len = PATH_MOST as u32;
        // SAFETY: the handle is open; `path` has room for `len` characters.
        let named = done(unsafe { QueryFullProcessImageNameW(raw(&process), 0, path.as_mut_ptr(), &mut len) }).is_ok();
        let image = named.then(|| {
            use std::os::windows::ffi::OsStringExt;
            std::ffi::OsString::from_wide(&path[..PATH_MOST.min(len as usize)]).into()
        });
        Some(Member { process, born, image })
    }

    /// Ends every process of the job, and a process with the image `helper`
    /// and the console only when no other one is left (module text). Returns
    /// when they are gone, or at `until`.
    pub fn end_all(&self, helper: Option<&Program>, until: Instant) {
        let console = console();
        let goes_last = |member: &Member| member.image.as_deref().is_some_and(|image| [helper, console.as_ref()].into_iter().flatten().any(|last| last.is(image)));
        let mut last = Vec::new();
        while Instant::now() < until {
            let Ok(ids) = self.list() else { break };
            let mut others;
            (last, others) = ids.into_iter().filter_map(|id| self.member(id)).partition::<Vec<Member>, _>(goes_last);
            if others.is_empty() {
                break;
            }
            others.sort_by_key(|member| member.born);
            for member in &others {
                // SAFETY: the handle is open for as long as `member` lives.
                unsafe { TerminateProcess(raw(&member.process), ENDED) };
                member.wait(until);
            }
        }
        // SAFETY: the handle is open.
        unsafe { TerminateJobObject(raw(&self.0), ENDED) };
        // (a process leaves the list a moment before its handle says it is gone)
        for member in &last {
            member.wait(until);
        }
        while Instant::now() < until && self.list().is_ok_and(|ids| !ids.is_empty()) {
            std::thread::sleep(Duration::from_millis(1));
        }
    }
}

/// The program that is the console of others. Not looked up on the disk.
fn console() -> Option<Program> {
    let folder = super::windows::system_folder().ok()?;
    Some(Program(vec![plain(&Path::new(&folder.to_os().ok()?).join("conhost.exe"))]))
}

/// A path as a text to compare: without a difference of case, of the two
/// separators, and of the prefix for long paths.
fn plain(path: &Path) -> String {
    let path = path.to_string_lossy().to_lowercase().replace('/', "\\");
    match (path.strip_prefix(r"\\?\unc\"), path.strip_prefix(r"\\?\")) {
        (Some(share), _) => format!(r"\\{share}"),
        (_, Some(rest)) => rest.to_string(),
        _ => path,
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// A process of a test, whatever becomes of its number.
    pub struct Watched(OwnedHandle);

    impl Watched {
        pub fn new(id: u32) -> Watched {
            // SAFETY: the call takes numbers alone.
            let handle = unsafe { OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, id) };
            assert!(!handle.is_null(), "{}", io::Error::last_os_error());
            // SAFETY: the handle is a new one that nothing else owns.
            Watched(unsafe { OwnedHandle::from_raw_handle(handle as _) })
        }

        pub fn is_there(&self) -> bool {
            // SAFETY: the handle is open.
            unsafe { WaitForSingleObject(raw(&self.0), 0) != 0 }
        }

        /// When it was made and when it ended.
        pub fn times(&self) -> (u64, u64) {
            let mut times = [FILETIME::default(); 4];
            let [made, ended, kernel, user] = &mut times;
            // SAFETY: the handle is open; the four are valid for the call.
            done(unsafe { GetProcessTimes(raw(&self.0), made, ended, kernel, user) }).unwrap();
            let of = |time: FILETIME| u64::from(time.dwHighDateTime) << 32 | u64::from(time.dwLowDateTime);
            (of(times[0]), of(times[1]))
        }
    }

    impl Drop for Watched {
        fn drop(&mut self) {
            // SAFETY: the handle is open. (One that has ended is not ended again.)
            unsafe { TerminateProcess(raw(&self.0), 9) };
        }
    }

    /// Does the job of this process allow a start outside? The question of
    /// Cygwin's `spawn`. False: it does not, or there is no job.
    pub fn a_way_out() -> bool {
        use windows_sys::Win32::System::JobObjects::JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        // SAFETY: NULL is the job of this process; `limits` is whole, and its
        // size is given.
        let asked = unsafe { QueryInformationJobObject(std::ptr::null_mut(), JobObjectExtendedLimitInformation, (&raw mut limits).cast(), std::mem::size_of_val(&limits) as u32, std::ptr::null_mut()) };
        asked != 0 && limits.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_BREAKAWAY_OK != 0
    }

    #[test]
    fn a_job_without_a_process() {
        let job = Job::new().unwrap();
        assert!(job.list().unwrap().is_empty());
        // this process is in no job of its own making
        assert!(job.member(std::process::id()).is_none() && job.member(0).is_none());
        job.end_all(None, Instant::now() + Duration::from_secs(5));
        job.let_go().unwrap();
    }

    #[test]
    fn one_program_has_one_path() {
        let exe = std::env::current_exe().unwrap();
        let text = plain(&exe);
        let program = Program::new(&exe);
        for other in [text.to_uppercase(), text.replace('\\', "/"), format!(r"\\?\{text}")] {
            assert!(program.is(Path::new(&other)), "{other}");
        }
        assert!(!program.is(exe.parent().unwrap()) && !program.is(Path::new("")));
        // one that is written with a detour is looked up once, and both forms count
        let detour = exe.parent().unwrap().join("..").join(exe.parent().unwrap().file_name().unwrap()).join(exe.file_name().unwrap());
        let program = Program::new(&detour);
        assert!(program.is(&exe) && program.is(&detour));
        // an image is not looked up: the same detour is another text
        assert!(!Program::new(&exe).is(&detour));
        // a share, as a text (`plain` asks nobody)
        assert_eq!(plain(Path::new(r"\\?\UNC\192.0.2.1\a\B.exe")), r"\\192.0.2.1\a\b.exe");
        // no file: the text alone
        assert!(Program::new(&exe.join("none")).is(&exe.join("NONE")));
    }
}

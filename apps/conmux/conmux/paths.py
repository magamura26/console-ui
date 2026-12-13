"""Runtime and state directories, socket and lock paths.

The runtime dir holds the socket and the lock file and nothing else (it is
tmpfs). Everything that must not live in RAM goes to the state dir.
"""
import os
import re
import stat

DEFAULT_NAME = "default"
_NAME_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,64}\Z")
_DRVFS_RE = re.compile(r"\A/mnt/[A-Za-z](/|\Z)")
_SUN_PATH_MAX = 108  # sizeof(sockaddr_un.sun_path) on Linux


class PathError(Exception):
    """A directory or name that conmux refuses to use."""


def valid_name(name):
    """Return *name* if it is a valid server or session name, else raise."""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise PathError("invalid name %r (allowed: A-Z a-z 0-9 _ . -, 1 to 64 characters)" % (name,))
    return name


def _is_drvfs(path):
    return bool(_DRVFS_RE.match(path))


def _absolute_env(var):
    value = os.environ.get(var)
    if value and os.path.isabs(value):
        return value
    return None


def runtime_dir_path():
    """The runtime dir path, without touching the filesystem."""
    base = _absolute_env("XDG_RUNTIME_DIR")
    if base:
        return os.path.join(base, "conmux")
    return "/tmp/conmux-%d" % os.getuid()


def state_dir_path():
    """The state dir path, without touching the filesystem."""
    base = _absolute_env("XDG_STATE_HOME")
    if base:
        return os.path.join(base, "conmux")
    return os.path.join(os.path.expanduser("~"), ".local", "state", "conmux")


def config_dir_path():
    """The user's config dir (``$XDG_CONFIG_HOME/conmux``, default
    ``~/.config/conmux``), without touching the filesystem: layout files and
    trigger files are read from here and from nowhere else."""
    base = _absolute_env("XDG_CONFIG_HOME")
    if base:
        return os.path.join(base, "conmux")
    return os.path.join(os.path.expanduser("~"), ".config", "conmux")


def _secure_dir(path, refuse_drvfs):
    path = os.path.abspath(path)
    if refuse_drvfs and (_is_drvfs(path) or _is_drvfs(os.path.realpath(os.path.dirname(path)))):
        raise PathError("%s is on a Windows drive (drvfs); sockets do not work there" % path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    except OSError as e:
        raise PathError("cannot create %s: %s" % (path, e.strerror or e))
    try:
        st = os.lstat(path)
    except OSError as e:
        raise PathError("cannot stat %s: %s" % (path, e.strerror or e))
    if stat.S_ISLNK(st.st_mode):
        raise PathError("%s is a symbolic link" % path)
    if not stat.S_ISDIR(st.st_mode):
        raise PathError("%s is not a directory" % path)
    if st.st_uid != os.getuid():
        raise PathError("%s is not owned by you" % path)
    if st.st_mode & 0o077:
        # Ours, so fix it; through a descriptor so a swap cannot redirect us.
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as e:
            raise PathError("cannot open %s: %s" % (path, e.strerror or e))
        try:
            st2 = os.fstat(fd)
            if st2.st_uid != os.getuid() or not stat.S_ISDIR(st2.st_mode):
                raise PathError("%s changed while being checked" % path)
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    return path


def private_subdir(base, name):
    """``base/name`` created 0700 when missing, verified like the state dir
    (a real directory of ours, not a link); returns its path."""
    return _secure_dir(os.path.join(base, name), refuse_drvfs=False)


def runtime_dir():
    """Create (0700) and verify the runtime dir; return its path."""
    return _secure_dir(runtime_dir_path(), refuse_drvfs=True)


def state_dir():
    """Create (0700) and verify the state dir; return its path."""
    return _secure_dir(state_dir_path(), refuse_drvfs=False)


def open_private(path, flags=os.O_WRONLY, exist_ok=False):
    """Open a file of the state dir that only the user may read: created
    0600 with ``O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC`` (a planted file
    or symbolic link at ``path`` is never followed). With ``exist_ok`` an
    existing file is opened instead (``O_NOFOLLOW``), but only when it is a
    regular file owned by the caller, and it is set back to 0600.
    ``flags`` is the access mode plus e.g. ``O_APPEND``. Returns the fd;
    raises ``FileExistsError`` (exists, ``exist_ok`` false), ``PathError``
    (not a regular file of ours) or ``OSError`` (``ELOOP`` for a link).

    The one place the log, the spill files and (X6) the recordings are
    opened."""
    base = flags | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(path, base | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not exist_ok:
            raise
    fd = os.open(path, base)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode):
            raise PathError("%s is not a regular file of yours" % path)
        if stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def socket_path(name=DEFAULT_NAME):
    """``<runtime dir>/<name>.sock`` (creates and verifies the runtime dir)."""
    path = os.path.join(runtime_dir(), valid_name(name) + ".sock")
    if len(os.fsencode(path)) >= _SUN_PATH_MAX:
        raise PathError("socket path too long: %s" % path)
    return path


def lock_path(name=DEFAULT_NAME):
    """``<runtime dir>/<name>.lock`` (creates and verifies the runtime dir)."""
    return os.path.join(runtime_dir(), valid_name(name) + ".lock")

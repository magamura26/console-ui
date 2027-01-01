"""A program that stands in for ssh in ``test_remote.py``. Not a test module.

    python -I sftp_stand_in.py <folder> <file to hold> [silent] [refuse]
                               [ask=<step>,...] [takes=<file>] [notes=<file>]
                               [owner=<number>:<number>]

It speaks SFTP version 3 on its input and output and shows ``<folder>`` as
``/``: enough of it for a listing, a read and a copy to the server. It
connects to nothing. While it runs it holds a lock on the first byte of the
file, so a test can tell that it is gone (``held``). ``silent``: it never
answers. ``refuse``: it says why not and ends. ``owner``: the user and the
group every entry is said to be of.

``ask``: before it serves, it asks as OpenSSH does (``readpass.c``,
``ssh_askpass``): the program that ``SSH_ASKPASS`` names is started with the
question as its one argument, what it prints up to the line end is the
answer, and an exit status other than 0 is no answer. The steps: ``password``
(of ``me`` at ``host``; the one in the file ``takes`` lets in, and nothing is
asked after it), ``hostkey`` (anything but ``yes`` ends it, as ssh ends),
``code``, and ``jump``, which is no question: a second stand-in is started, as ssh
starts one for ``ProxyJump`` (on Windows as the ssh of Git for Windows does, a
program of Cygwin: outside its job when the job allows that). It asks for a code twice, holds ``<file to hold>2``
and writes the same ``notes``. A stand-in that asked for a password and got no right one ends as
ssh does. What it asked and
what came is a line each in the file ``notes``; of a password only whether it
was the right one. ``leak``: an answer was in its own arguments or
environment.
"""
import os
import stat
import struct
import subprocess
import sys
import time

#: The questions, in the words of OpenSSH (``sshconnect2.c``,
#: ``sshconnect.c``). The address is one of the range for examples.
QUESTIONS = {
    "password": "me@host's password: ",
    "hostkey": "The authenticity of host 'host (192.0.2.7)' can't be established.\n"
               "ED25519 key fingerprint is SHA256:wJbPnEoWTD1LOc0mRbNIevf0LSSzBXZsO6xD6yfOi8Y.\n"
               "This key is not known by any other names.\n"
               "Are you sure you want to continue connecting (yes/no/[fingerprint])? ",
    "code": "Verification code: ",
}

#: What the switch ``owner`` says, or nothing.
OWNER = []

OK, EOF, NO_SUCH_FILE, PERMISSION_DENIED, FAILURE, UNSUPPORTED = 0, 1, 2, 3, 4, 8


def lock(handle):
    """Lock the first byte of an open file for this process alone; False
    when another process has it."""
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
    except OSError:
        return False
    return True


def held(path):
    """Does a stand-in that runs hold the file?"""
    try:
        handle = open(path, "r+b")
    except OSError:
        return False
    with handle:
        return not lock(handle)


class Fields(object):
    """The fields of a request."""

    def __init__(self, data):
        self.data, self.at = data, 0

    def u32(self):
        self.at += 4
        return struct.unpack(">I", self.data[self.at - 4:self.at])[0]

    def u64(self):
        self.at += 8
        return struct.unpack(">Q", self.data[self.at - 8:self.at])[0]

    def string(self):
        n = self.u32()
        self.at += n
        return self.data[self.at - n:self.at]

    def attrs(self):
        """``(size, mode, times)`` of what a request sets."""
        flags = self.u32()
        size = self.u64() if flags & 1 else None
        if flags & 2:
            self.u32(), self.u32()
        mode = self.u32() if flags & 4 else None
        times = (self.u32(), self.u32()) if flags & 8 else None
        return size, mode, times


def text(data):
    return struct.pack(">I", len(data)) + data


def attrs(st):
    kind = stat.S_IFDIR | 0o755 if stat.S_ISDIR(st.st_mode) else stat.S_IFREG | 0o644
    mode = st.st_mode if sys.platform != "win32" else kind
    uid, gid = OWNER or (st.st_uid, st.st_gid)
    return struct.pack(">IQIIIII", 0xf, st.st_size, uid, gid, mode,
                       int(st.st_atime), int(st.st_mtime))


def status(code):
    return 101, struct.pack(">I", code) + text(b"" if code == OK else b"the stand-in says no") + text(b"")


def failed(e):
    if isinstance(e, FileNotFoundError):
        return status(NO_SUCH_FILE)
    return status(PERMISSION_DENIED if isinstance(e, PermissionError) else FAILURE)


class Server(object):
    def __init__(self, root):
        self.root, self.open, self.last = root, {}, 0

    def local(self, remote):
        parts = []
        for part in remote.decode("utf-8", "surrogateescape").split("/"):
            if part == "..":
                del parts[-1:]
            elif part not in ("", "."):
                parts.append(part)
        return os.path.join(self.root, *parts), "/" + "/".join(parts)

    def handle(self, what):
        self.last += 1
        self.open[self.last] = what
        return 102, text(struct.pack(">I", self.last))

    def answer(self, kind, f):
        try:
            return self.request(kind, f)
        except OSError as e:
            return failed(e)

    def request(self, kind, f):
        if kind == 16:                                  # REALPATH
            return 104, struct.pack(">I", 1) + text(self.local(f.string())[1].encode()) + text(b"") + \
                struct.pack(">I", 0)
        if kind in (7, 17):                             # LSTAT, STAT
            path = self.local(f.string())[0]
            return 105, attrs(os.lstat(path) if kind == 7 else os.stat(path))
        if kind == 11:                                  # OPENDIR
            path = self.local(f.string())[0]
            names = [(name, os.lstat(os.path.join(path, name))) for name in os.listdir(path)]
            return self.handle(names)
        if kind == 3:                                   # OPEN
            path = self.local(f.string())[0]
            flags = f.u32()
            sys.stderr.write("open %s\n" % os.path.basename(path))
            sys.stderr.flush()
            how = os.O_RDWR if flags & 2 else os.O_RDONLY
            for bit, flag in ((8, os.O_CREAT), (0x10, os.O_TRUNC), (0x20, os.O_EXCL)):
                if flags & bit:
                    how |= flag
            return self.handle(os.open(path, how | getattr(os, "O_BINARY", 0), 0o600))
        if kind in (4, 5, 6, 8, 10, 12):
            number = struct.unpack(">I", f.string())[0]
            what = self.open.get(number)
            if what is None:
                return status(FAILURE)
            if kind == 4:                               # CLOSE
                del self.open[number]
                if isinstance(what, int):
                    os.close(what)
                return status(OK)
            if kind == 12:                              # READDIR
                if not what:
                    return status(EOF)
                some, what[:] = what[:50], what[50:]
                return 104, struct.pack(">I", len(some)) + b"".join(
                    text(name.encode("utf-8", "surrogateescape")) + text(b"") + attrs(st) for name, st in some)
            if kind == 5:                               # READ
                offset, length = f.u64(), f.u32()
                os.lseek(what, offset, os.SEEK_SET)
                data = os.read(what, length)
                return (103, text(data)) if data else status(EOF)
            if kind == 6:                               # WRITE
                os.lseek(what, f.u64(), os.SEEK_SET)
                os.write(what, f.string())
                return status(OK)
            if kind == 8:                               # FSTAT
                return 105, attrs(os.fstat(what))
            size, _mode, _times = f.attrs()             # FSETSTAT: the size only
            if size is not None:
                os.ftruncate(what, size)
            return status(OK)
        if kind == 18:                                  # RENAME
            old, new = self.local(f.string())[0], self.local(f.string())[0]
            if os.path.lexists(new):
                return status(FAILURE)
            os.rename(old, new)
            return status(OK)
        if kind == 13:                                  # REMOVE
            os.remove(self.local(f.string())[0])
            return status(OK)
        if kind == 14:                                  # MKDIR
            os.mkdir(self.local(f.string())[0])
            return status(OK)
        return status(UNSUPPORTED)


def outside():
    """The flags a program of Cygwin starts another one with: it asks its job, and
    when that allows a start outside (JOB_OBJECT_LIMIT_BREAKAWAY_OK) it is one."""
    if sys.platform != "win32":
        return 0
    import ctypes
    limits = (ctypes.c_uint32 * 16)()       # JOBOBJECT_BASIC_LIMIT_INFORMATION, 64 bytes
    asked = ctypes.windll.kernel32.QueryInformationJobObject(None, 2, limits, 64, None)
    # (LimitFlags is behind two numbers of 8 bytes)
    return subprocess.CREATE_BREAKAWAY_FROM_JOB if asked and limits[4] & 0x800 else 0


def let_in(switches, *second):
    """Ask what the switch ``ask`` says. True: go on and serve. ``second``: the
    folder and the file to hold of the stand-in that ``jump`` starts."""
    said = dict(switch.split("=", 1) for switch in switches if "=" in switch)
    steps = [step for step in said.get("ask", "").split(",") if step]
    if not steps:
        return True
    takes = None
    if "takes" in said:
        with open(said["takes"], encoding="utf-8") as f:
            takes = f.read()

    def note(line):
        with open(said["notes"], "a", encoding="utf-8") as f:
            f.write(line + "\n")

    helper = os.environ.get("SSH_ASKPASS")
    for step in steps:
        if step == "jump":
            subprocess.run([sys.executable, "-I", os.path.abspath(__file__)] + list(second)
                           + ["ask=code,code", "notes=" + said["notes"]],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           creationflags=outside())
            continue
        answer = None
        if helper:
            done = subprocess.run([helper, QUESTIONS[step]], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=outside())
            if done.returncode == 0:
                answer = done.stdout.decode("utf-8", "replace").split("\n")[0].rstrip("\r")
        if answer and len(answer) > 3 and (any(answer in arg for arg in sys.argv)
                                          or any(answer in v for v in os.environ.values())):
            note("leak")
        if step == "password":
            note("asked password %s" % ("none" if answer is None else
                                        "right" if answer == takes else "wrong"))
            if answer is not None and answer == takes:
                return True
        else:
            note("asked %s %s" % (step, answer))
            if step == "hostkey" and answer != "yes":
                sys.stderr.write("Host key verification failed.\n")
                return False
    if takes is None or "password" not in steps:
        return True
    sys.stderr.write("me@host: Permission denied (publickey,password,keyboard-interactive).\n")
    return False


def main(argv):
    root, hold, switches = argv[0], argv[1], argv[2:]
    OWNER[:] = [int(n) for switch in switches if switch.startswith("owner=")
                for n in switch[6:].split(":")]
    keep = open(hold, "a+b")
    keep.write(b"x")
    keep.flush()
    lock(keep)
    if "refuse" in switches:
        sys.stderr.write("Permission denied (publickey).\n")
        return 255
    if not let_in(switches, root, hold + "2"):
        return 255
    if "silent" in switches:
        sys.stderr.write("nobody home\n")
        sys.stderr.flush()
        time.sleep(120)                 # not for ever: nothing stays behind for long
        return 0
    server, source, sink = Server(root), sys.stdin.buffer, sys.stdout.buffer
    while True:
        head = source.read(4)
        if len(head) < 4:
            return 0
        packet = source.read(struct.unpack(">I", head)[0])
        kind, f = packet[0], Fields(packet[1:])
        if kind == 1:                                   # INIT
            reply, body = 2, struct.pack(">I", 3)
        else:
            number = struct.pack(">I", f.u32())
            reply, body = server.answer(kind, f)
            body = number + body
        sink.write(struct.pack(">IB", len(body) + 1, reply) + body)
        sink.flush()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

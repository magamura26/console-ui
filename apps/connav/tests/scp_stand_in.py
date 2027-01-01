"""A program that stands in for ``ssh ... <host> sh`` where there is a real
``/bin/sh``. Not a test module.

    python -I scp_stand_in.py <folder> <file to hold> <folder for the scp>

It becomes ``/bin/sh``, which starts in ``<folder>`` and finds this file under
the name ``scp`` before any other. It connects to nothing. While it runs it
holds a lock on the first byte of the file (``sftp_stand_in.held``).

    python -I scp_stand_in.py --scp -f|-t <path>

plays the ``scp`` of a host for one file, as OpenSSH's ``scp.c`` does
(``source``, ``sink``).
"""
import os
import sys


def scp(way, path):
    def answer():
        if os.read(0, 1) != b"\0":
            sys.exit(1)

    def say(data):
        while data:
            data = data[os.write(1, data):]

    if way == "-f":
        answer()
        with open(path, "rb") as f:
            data = f.read()
        say(b"C0644 %d %s\n" % (len(data), os.path.basename(os.fsencode(path))))
        answer()
        say(data + b"\0")
        answer()
        return
    say(b"\0")
    record = b""
    while not record.endswith(b"\n"):
        record += os.read(0, 1)
    left = int(record.split(b" ")[1])
    say(b"\0")
    with open(path, "r+b") as f:
        while left:
            data = os.read(0, min(left, 65536))
            if not data:
                sys.exit(1)
            f.write(data)
            left -= len(data)
    answer()
    say(b"\0")
    if os.read(0, 2) == b"E\n":
        say(b"\0")


def main(folder, hold, own):
    import fcntl
    # The lock stays with the process as long as it closes no descriptor of the
    # file: the shell takes the low numbers for itself, so this one is high.
    with open(hold, "w+b") as handle:
        kept = fcntl.fcntl(handle, fcntl.F_DUPFD, 60)
    fcntl.lockf(kept, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
    script = os.path.join(own, "scp")
    with open(script, "w") as f:
        f.write("#!/bin/sh\nexec '%s' -I '%s' --scp \"$@\"\n" % (sys.executable, os.path.abspath(__file__)))
    os.chmod(script, 0o755)
    os.chdir(folder)
    os.execve("/bin/sh", ["sh"], {"PATH": own + ":/usr/bin:/bin", "HOME": folder,
                                  "HISTFILE": "/dev/null"})


if __name__ == "__main__":
    if sys.argv[1] == "--scp":
        scp(*sys.argv[2:])
    else:
        main(*sys.argv[1:])

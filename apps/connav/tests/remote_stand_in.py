"""A program that stands in for ssh with a command, and for the shell of a
server behind it, in ``test_remote_shell.py``. Not a test module.

    python -I remote_stand_in.py <folder> <log> [ask=<step>,...] [takes=<file>]
                                 [notes=<file>] -- <the arguments of ssh>

It connects to nothing. ``<folder>`` is ``/`` of the server. A line of JSON
goes to the file ``<log>`` for each run: its process id, the arguments of ssh,
whether it has a terminal, and the names of the variables for the questions of
ssh that it got. ``ask``, ``takes``, ``notes``: as for ``sftp_stand_in.py``.

The last argument is the line for the login shell of the server. It is read
into words as a POSIX shell does (``shlex``): ``exec sh -c <script> sh
<folder> [<line>]``. Nothing of it is run. A line says what the stand-in does:

    touch <name>    make a file in the folder
    hold            go on until the terminal goes away
    fail            end with status 3
    anything else   write "ran <line> in <folder>"

Without a line it is a shell: it writes "shell in <folder>", then "got <text>"
for each line it reads, until ``exit``.
"""
import json
import os
import shlex
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sftp_stand_in  # noqa: E402


def local(root, folder):
    return os.path.join(root, *[part for part in folder.split("/") if part])


def main(argv):
    cut = argv.index("--")
    root, log, switches, args = argv[0], argv[1], argv[2:cut], argv[cut + 1:]
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "pid": os.getpid(), "args": args, "tty": os.isatty(0) and os.isatty(1),
            "env": sorted(name for name in os.environ if "ASKPASS" in name.upper())}) + "\n")
    if not sftp_stand_in.let_in(switches):
        return 255
    words = shlex.split(args[-1])
    if words[:3] != ["exec", "sh", "-c"] or words[4] != "sh" or len(words) not in (6, 7):
        print("no line for a login shell: %r" % (words,))
        return 2
    folder = words[5]
    if not os.path.isdir(local(root, folder)):
        print("cd: no such folder")
        return 1
    if len(words) == 6:
        print("shell in " + folder, flush=True)
        for line in sys.stdin:
            line = line.strip()
            if line == "exit":
                return 0
            print("got " + line, flush=True)
        return 0
    line = words[6]
    if line.startswith("touch "):
        with open(os.path.join(local(root, folder), line[6:]), "w"):
            pass
    elif line == "hold":
        print("holding", flush=True)
        time.sleep(120)                 # not for ever: nothing stays behind for long
    elif line == "fail":
        return 3
    else:
        print("ran %s in %s" % (line, folder), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

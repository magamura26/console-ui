"""Helpers for the ``attach --ssh`` tests (X7.13): a stand-in for ``ssh``.

``write_standin(dir)`` writes an executable script; ``CONMUX_SSH`` points at
it. Like ssh it takes ``-T [options] -- HOST COMMAND``, ignores the host and
runs COMMAND locally (the word ``conmux`` becomes ``python -m conmux``) with
the environment it was started in, its standard input and output being what
ssh's would be. It records its argv and pid as one JSON line in
``$STANDIN_LOG``. Switches (environment variables):

    STANDIN_BANNER   written to standard output before the command (noise)
    STANDIN_STDERR   written to standard error before the command (ssh's
                     own messages, such as a host key warning)
    STANDIN_FAKE     python code run instead of the command (a stand-in server)
    STANDIN_COUNT    path of a file that holds the bytes that crossed (up to the
                     remote side, down from it) as two 20 digit numbers; the
                     command runs as a child behind a relay (the benchmark)
    STANDIN_WRAP     the command runs as a child; on SIGTERM this text goes to
                     standard error and the stand-in exits 255 (ssh's status
                     for a lost connection)
    STANDIN_ENV      a JSON object of environment variables set for the remote
                     command only (F7.8: the "remote" is a second server in its
                     own XDG directories, with its own HOME)
"""
import os
import stat
import sys

SCRIPT = r'''#!%(py)s
import json, os, shlex, signal, subprocess, sys
args = sys.argv[1:]
log = os.environ.get("STANDIN_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"pid": os.getpid(), "argv": args}) + "\n")
i = args.index("--")
host, cmd = args[i + 1], args[i + 2]
if os.environ.get("STANDIN_BANNER"):
    sys.stdout.write(os.environ["STANDIN_BANNER"])
    sys.stdout.flush()
if os.environ.get("STANDIN_STDERR"):
    sys.stderr.write(os.environ["STANDIN_STDERR"] + "\n")
    sys.stderr.flush()
words = shlex.split(cmd)
if os.environ.get("STANDIN_ENV"):
    os.environ.update(json.loads(os.environ["STANDIN_ENV"]))
if os.environ.get("STANDIN_FAKE"):
    words = [sys.executable, "-c", os.environ["STANDIN_FAKE"]]
elif words[0] == "conmux":
    words[0:1] = [sys.executable, "-m", "conmux"]
elif not os.path.isabs(words[0]) and words[0] not in ("env", "python3"):
    sys.stderr.write("sh: 1: %%s: not found\n" %% words[0])
    sys.exit(127)
if os.environ.get("STANDIN_COUNT"):
    import threading
    child = subprocess.Popen(words, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    cfd = os.open(os.environ["STANDIN_COUNT"], os.O_WRONLY | os.O_CREAT, 0o600)
    counts = [0, 0]
    def publish():
        os.pwrite(cfd, b"%%020d %%020d\n" %% tuple(counts), 0)
    def up():
        while True:
            d = os.read(0, 65536)
            if not d:
                break
            counts[0] += len(d)
            publish()
            child.stdin.write(d)
            child.stdin.flush()
        child.stdin.close()
    def down():
        while True:
            d = os.read(child.stdout.fileno(), 65536)
            if not d:
                break
            counts[1] += len(d)
            publish()
            os.write(1, d)
    publish()
    t = threading.Thread(target=up, daemon=True)
    t.start()
    down()
    os._exit(child.wait())
if os.environ.get("STANDIN_WRAP"):
    child = subprocess.Popen(words)
    def term(*_):
        sys.stderr.write(os.environ["STANDIN_WRAP"] + "\n")
        sys.stderr.flush()
        child.kill()
        os._exit(255)
    signal.signal(signal.SIGTERM, term)
    os._exit(child.wait())
os.execvp(words[0], words)
'''

#: A stand-in server: reads HELLO and answers it with an ERROR about the
#: protocol version (``details`` as the real server sends them).
FAKE_MISMATCH = r'''
import json, os, sys
from conmux import proto as P
r = P.Reader(0, accept=P.CLIENT_TYPES)
done = False
while not done:
    for m in r.read():
        done = True
        break
    if r.eof:
        break
det = json.loads(os.environ["FAKE_DETAILS"])
msg = "protocol version mismatch: client speaks 1-1, server speaks %d-%d" % tuple(det["server"])
os.write(1, P.pack(P.ERROR, P.encode_error(P.E_VERSION, msg, det)))
'''

#: A stand-in server that answers HELLO with a WELCOME for a protocol
#: version the client does not speak (the client's own check refuses it).
FAKE_WELCOME = r'''
import os
from conmux import proto as P
r = P.Reader(0, accept=P.CLIENT_TYPES)
done = False
while not done:
    for m in r.read():
        done = True
        break
    if r.eof:
        break
os.write(1, P.pack(P.WELCOME, P.encode_welcome(9, 1, 0, {"server": "conmux 9.0.0"})))
'''


def write_standin(directory, name="ssh"):
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write(SCRIPT % {"py": sys.executable})
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path

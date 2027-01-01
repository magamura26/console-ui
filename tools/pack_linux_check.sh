#!/bin/sh
# Try out an archive of pack_linux.py as a client would:
#
#     sh pack_linux_check.sh ARCHIVE.tar.gz
#
# An install archive is unpacked, checked, installed, checked again, every
# program in it is started in a pseudo terminal and ended, and everything is
# removed again. After that the home folder must be as it was. A source archive
# is built with an empty Cargo home, and its programs are started in place.
#
# All of it happens in a new folder ~/.conui-check.*, the home folder of the check, in
# namespaces of its own (unshare): there is no network, and no process of this
# machine can be seen or reached. When it ends, every process it started ends.
# Exit status 0: the archive passed.
set -u
unset CDPATH

# Only absolute entries of PATH count: no tool comes from the working folder.
clean=
IFS=:
set -f
for d in ${PATH-}; do
    case $d in /*) clean=${clean:+$clean:}$d ;; esac
done
set +f
unset IFS
PATH=${clean:-/usr/bin:/bin}
export PATH

die() {
    printf 'pack_linux_check.sh: %s\n' "$*" >&2
    exit 1
}

[ $# -eq 1 ] || { sed -n '2,4s/^# \{0,1\}//p' "$0" >&2; exit 2; }
[ -f "$1" ] || die "there is no file $1"
for name in python3 unshare tar timeout mktemp; do
    command -v "$name" >/dev/null 2>&1 || die "$name is needed and was not found in PATH"
done
unshare -rnpf --mount-proc true 2>/dev/null ||
    die "unshare cannot make a user, network and process namespace here, so the archive cannot be tried"

# rustc and cargo themselves, for a source archive: those of rustup in ~/.cargo
# would look for their settings in the home folder
rust=$(PATH=$PATH:${CARGO_HOME:-${HOME-}/.cargo}/bin; cd / && rustc --print sysroot 2>/dev/null)

# In the home folder and not in /tmp: cargo reads .cargo/config.toml in every
# folder above a build, and in /tmp everybody can put one.
[ -d "${HOME-}" ] || die "HOME names no folder"
work=$(cd -- "$HOME" && mktemp -d "$(pwd -P)/.conui-check.XXXXXX") || die "cannot make a temporary folder in $HOME"
trap 'rm -rf -- "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
mkdir "$work/in" "$work/cwd" "$work/cargo" "$work/home" &&
    mkdir -m 700 "$work/run" "$work/state" "$work/config" "$work/data" "$work/cache" || exit 1
cp -- "$1" "$work/in/" || exit 1
[ ! -f "$1.sha256" ] || cp -- "$1.sha256" "$work/in/" || exit 1

cat > "$work/check.py" <<'PYTHON'
import fcntl
import hashlib
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time

WORK, RUST = sys.argv[1:3]
HOME = os.path.join(WORK, "home")
CWD = os.path.join(WORK, "cwd")
ENV = dict(os.environ)
MARKUP = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]P_^][^\x07\x1b]*(?:\x07|\x1b\\)|[()][A-Z0-9]|[=>78cM])")


def ok(text):
    print("ok    " + text, flush=True)


def fail(text, said=""):
    print("FAIL  " + text)
    for line in said.splitlines()[-25:]:
        print("        " + line)
    sys.exit(1)


def run(what, *command, **kw):
    """The output of *command*; it has to end with status *code*."""
    code = kw.pop("code", 0)
    kw.setdefault("cwd", CWD)
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=kw.pop("limit", 60), env=dict(ENV, **kw.pop("env", {})), **kw)
    except subprocess.TimeoutExpired as e:
        fail(what + ": does not end", (e.stdout or b"").decode("utf-8", "replace"))
    said = done.stdout.decode("utf-8", "replace")
    if done.returncode != code:
        fail("%s: status %d" % (what, done.returncode), said)
    return said


def tree(folder):
    """{path: (mode, content or link target)} of what is below *folder*."""
    out = {}
    for base, dirs, files in os.walk(folder):
        for name in dirs + files:
            path = os.path.join(base, name)
            what = ""
            if os.path.islink(path):
                what = os.readlink(path)
            elif os.path.isfile(path):
                with open(path, "rb") as f:
                    what = hashlib.sha256(f.read()).hexdigest()
            out[os.path.relpath(path, folder)] = (os.lstat(path).st_mode, what)
    return out


def processes():
    """The command lines of all processes but this one and the first."""
    out = []
    for pid in os.listdir("/proc"):
        if pid.isdigit() and int(pid) not in (1, os.getpid()):
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    line = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            except OSError:
                continue
            if line:
                out.append(line)
    return out


class Terminal(object):
    """A program in a pseudo terminal."""

    def __init__(self, what, command, env, cwd):
        self.what, self.seen = what, b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(cwd)
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
                os.execvpe(command[0], command, dict(ENV, **env))
            finally:
                os._exit(127)

    def read(self, seconds):
        """Take what the program writes; False when it has closed the terminal."""
        if select.select([self.fd], [], [], seconds)[0]:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return False
            self.seen += data
            return bool(data)
        return True

    def text(self):
        return MARKUP.sub(b"", self.seen).decode("utf-8", "replace")

    def wait(self, wanted):
        """Until *wanted* is on the screen."""
        end = time.monotonic() + 20
        while wanted not in self.text():
            if not self.read(0.1) or time.monotonic() > end:
                fail("%s: %r does not appear in the terminal" % (self.what, wanted), self.text()[-1500:])

    def type(self, keys):
        os.write(self.fd, keys)

    def end(self):
        """The program has to end by itself, with status 0."""
        end = time.monotonic() + 20
        while time.monotonic() < end:
            self.read(0.05)
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                os.close(self.fd)
                if status:
                    fail("%s: ended with status %d" % (self.what, status >> 8 or -(status & 127)), self.text()[-1500:])
                return
        fail("%s: does not end" % self.what, self.text()[-1500:])


def try_convu(command, env, cwd):
    path = os.path.join(WORK, "text.txt")
    with open(path, "w") as f:
        f.write("a line for the check\n")
    term = Terminal("convu", command + [path], env, cwd)
    term.wait("a line for the check")
    term.type(b"\x11")      # Ctrl+Q
    term.end()
    ok("convu: opens a file in a terminal and quits")


def try_conmux(command, env, cwd):
    server = ["-L", "check"]
    term = Terminal("conmux new", command + ["new"] + server + ["-s", "checked"], env, cwd)
    term.wait("checked")
    term.type(b"echo sum-$((40+2))\r")
    term.wait("sum-42")
    term.type(b"\x02d")     # Ctrl+B d
    term.end()
    said = run("conmux ls", *(command + ["ls"] + server), env=env, cwd=cwd)
    if "checked" not in said:
        fail("conmux ls: the session is gone after detach", said)
    run("conmux kill-server", *(command + ["kill-server"] + server), env=env, cwd=cwd)
    ok("conmux: new, a command in its shell, detach, ls, kill-server")


def try_connav(command, env, cwd):
    folder = os.path.join(WORK, "panel")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "seen-by-the-engine"), "w"):
        pass
    said = run("connav --version", *(command + ["--version"]), env=env, cwd=cwd)
    if "engine" not in said.lower():
        fail("connav --version does not name the engine", said)
    term = Terminal("connav", command + [folder, folder], env, cwd)
    term.wait("seen-by-the-engine")
    term.type(b"\x1b[21~")      # F10
    term.end()
    ok("connav: lists a folder in a terminal and quits")


#: how to start and end each program; one that is missing here is an error
PROGRAMS = {"convu": try_convu, "conmux": try_conmux, "connav": try_connav}


def try_programs(modules, command, env, cwd):
    for name in modules:
        if name == "console_ui":
            continue
        if name not in PROGRAMS:
            fail("%s: pack_linux_check.sh does not know how to try it" % name)
        PROGRAMS[name](command(name), env(name), cwd)
    end = time.monotonic() + 10
    while processes() and time.monotonic() < end:
        time.sleep(0.05)
    if processes():
        fail("processes that are left", "\n".join(processes()))
    ok("no process is left")


def check_install(top, package):
    modules = package["modules"].split()
    before = tree(HOME)
    said = run("install.sh --check before the install", "sh", top + "/install.sh", "--check")
    if "nothing in %s/.local yet" % HOME not in said:
        fail("install.sh --check found an installed release", said)
    ok("install.sh --check before the install")
    if tree(HOME) != before:
        fail("install.sh --check changed files")
    run("install.sh", "sh", top + "/install.sh")
    ok("install.sh")
    if "connav" in modules and not os.access(HOME + "/.local/share/conui/current/lib/connav/_askpass", os.X_OK):
        fail("the helper program of connav cannot be started")
    ENV["PATH"] = HOME + "/.local/bin:" + ENV["PATH"]
    said = run("install.sh --check after the install", "sh", top + "/install.sh", "--check")
    version = re.search(r"^ok    Python: (\d+\.\d+)", said, re.M).group(1)
    rust = version in package["pythons"].split()
    wanted = ["installed: %s in" % package["release"], "PATH: has", "fapolicyd: "]
    wanted += ["Rust core: loads"] if rust else []
    wanted += ["%s: loads, %s" % (m, "with the Rust core" if rust else "in Python") for m in modules]
    for line in wanted:
        if "\nok    " + line not in said:
            fail("install.sh --check after the install: no line 'ok    %s'" % line, said)
    ok("install.sh --check after the install: %s, Python %s" % ("Rust core" if rust else "pure Python", version))
    if package["rust"] == "yes" and not rust:
        print("note  THE RUST CORE WAS NOT TRIED: the archive has it for Python %s, this machine has %s"
              % (package["pythons"], version))
    try_programs(modules, lambda name: [HOME + "/.local/bin/" + name], lambda name: {}, CWD)
    run("uninstall.sh", "sh", top + "/uninstall.sh")
    after = tree(HOME)
    # the installer leaves a prefix folder it made, when that is empty
    if ".local" in after and not [p for p in after if p.startswith(".local/")]:
        del after[".local"]
    if after != before:
        fail("uninstall.sh: the home folder is not as before", "\n".join(sorted(
            p for p in set(after) | set(before) if after.get(p) != before.get(p))))
    ok("uninstall.sh: the home folder is as before")


def check_source(top, package):
    if not RUST:
        fail("rustc is needed to try a source archive")
    # -B and no compiled files: what the build adds is the build
    ENV.update(PATH=RUST + "/bin:" + ENV["PATH"], CARGO_HOME=WORK + "/cargo", PYTHONDONTWRITEBYTECODE="1")
    if os.listdir(ENV["CARGO_HOME"]):
        fail("the Cargo home is not empty")
    start = time.monotonic()
    said = run("build-from-source.sh", "sh", top + "/build-from-source.sh", limit=600)
    if "\nloads  console_ui runs with the Rust core\n" not in said:
        fail("build-from-source.sh: the library was not loaded", said)
    ok("build-from-source.sh: built in %d s and loaded, %s" % (
        time.monotonic() - start, ", ".join(re.findall(r"^(?:rustc|cargo) [\d.]+", said, re.M))))
    try_programs(package["modules"].split(),
                 lambda name: ["python3", "-m", name] if name == "conmux" else ["python3", "apps/" + name],
                 lambda name: {"CONUI_CORE": "rust", "PYTHONPATH": ".:apps/" + name}, top)


def main():
    with open("/proc/net/dev") as f:
        cards = [line.split(":")[0].strip() for line in f if ":" in line]
    if cards != ["lo"]:
        fail("there is a network: " + ", ".join(cards))
    ok("no network")
    folder = os.path.join(WORK, "in")
    archive = [n for n in os.listdir(folder) if not n.endswith(".sha256")][0]
    if os.path.exists(os.path.join(folder, archive + ".sha256")):
        run(archive + ".sha256", "sha256sum", "-c", archive + ".sha256", cwd=folder)
        ok("the archive has the hash beside it")
    place = os.path.join(HOME, "unpacked")
    os.mkdir(place)
    run("tar", "tar", "-xzf", os.path.join(folder, archive), "-C", place)
    if len(os.listdir(place)) != 1:
        fail("the archive has more than one top folder", "\n".join(os.listdir(place)))
    top = os.path.join(place, os.listdir(place)[0])
    run("SHA256SUMS", "sha256sum", "-c", "--quiet", "SHA256SUMS", cwd=top)
    with open(os.path.join(top, "SHA256SUMS"), encoding="utf-8") as f:
        listed = {line[66:].rstrip("\n") for line in f}
    there = {p for p, (mode, what) in tree(top).items() if not os.path.isdir(os.path.join(top, p))}
    if there != listed | {"SHA256SUMS"}:
        fail("SHA256SUMS does not list every file", "\n".join(sorted(there ^ listed)))
    ok("unpacked, %d files as listed in SHA256SUMS" % len(listed))
    with open(os.path.join(top, "PACKAGE"), encoding="ascii") as f:
        package = dict(line.rstrip("\n").split("=", 1) for line in f)
    if os.path.exists(os.path.join(top, "build-from-source.sh")):
        check_source(top, package)
    else:
        check_install(top, package)


main()
PYTHON

# The time limit also ends what hangs: with the first process of the namespace
# go all others.
env -i HOME="$work/home" PATH=/usr/bin:/bin TERM=xterm-256color LANG=C.UTF-8 SHELL=/bin/sh \
    HISTFILE=/dev/null TMPDIR="$work/cache" XDG_RUNTIME_DIR="$work/run" XDG_STATE_HOME="$work/state" \
    XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache" \
    timeout -k 5 900 unshare -rnpf --mount-proc --kill-child python3 -I "$work/check.py" "$work" "$rust" </dev/null
status=$?
[ "$status" -ne 124 ] || die "the check took too long"
exit "$status"

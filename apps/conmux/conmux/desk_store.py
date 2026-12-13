"""Where ``conmux desk`` keeps its window positions:
``$XDG_STATE_HOME/conmux/desk.json`` (mode 0600), per server and session name.

    {"version": 1,
     "servers": {"default": {"windows": {"work": {"x": 0, "y": 0, "w": 60, "h": 17,
                                                  "max": false}},
                             "z": ["mail", "work"]}}}

``x, y, w, h`` are cells of the desk's work area as the person left them
(the desk clamps them to a smaller screen); ``z`` lists the names bottom
first. A file that is missing, damaged, too large, a link or not the user's
own reads as empty: positions are a convenience, never a reason to stop.
Standard library only; no console_ui.
"""
import json
import os
import stat

from conmux import paths

__all__ = ["FILE", "path", "load", "save", "parse"]

FILE = "desk.json"
#: Bytes read at most; a larger file is ignored.
MAX_BYTES = 256 * 1024
#: Window entries kept per server (the most recent ones win).
MAX_WINDOWS = 256
#: Largest coordinate or size taken from the file.
MAX_CELLS = 10000


def path():
    """The file's path (creates and verifies the state dir)."""
    return os.path.join(paths.state_dir(), FILE)


def _read(p):
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_size > MAX_BYTES):
            return None
        data = b""
        while len(data) <= MAX_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_BYTES:
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _cells(v, lo):
    return type(v) is int and lo <= v <= MAX_CELLS


def parse(doc, server):
    """The entry of ``server`` in a parsed file, checked:
    ``{"windows": {name: (x, y, w, h, maxed)}, "z": [name, ...]}``. Anything
    malformed is left out."""
    out = {"windows": {}, "z": []}
    if not isinstance(doc, dict) or doc.get("version") != 1:
        return out
    servers = doc.get("servers")
    entry = servers.get(server) if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        return out
    wins = entry.get("windows")
    if isinstance(wins, dict):
        for name, g in list(wins.items())[:MAX_WINDOWS]:
            try:
                paths.valid_name(name)
            except paths.PathError:
                continue
            if not isinstance(g, dict):
                continue
            x, y, w, h = g.get("x"), g.get("y"), g.get("w"), g.get("h")
            if _cells(x, 0) and _cells(y, 0) and _cells(w, 1) and _cells(h, 1):
                out["windows"][name] = (x, y, w, h, g.get("max") is True)
    z = entry.get("z")
    if isinstance(z, list):
        out["z"] = [n for n in z[:MAX_WINDOWS] if isinstance(n, str) and n in out["windows"]]
    return out


def load(server):
    """``parse`` of the file for ``server``; empty when there is none."""
    try:
        p = path()
    except (paths.PathError, OSError):
        return parse(None, server)
    return parse(_read(p), server)


def save(server, windows, z, drop=()):
    """Store ``windows`` (``{name: (x, y, w, h, maxed)}``) and ``z`` for
    ``server``, keeping what the file holds for other servers and for names
    not in ``windows``, except the names in ``drop`` (a session renamed:
    its old name goes). Written to a 0600 temporary file, then renamed over
    the old one. Returns the error text, or None."""
    try:
        p = path()
    except (paths.PathError, OSError) as e:
        return str(e)
    doc = _read(p)
    if not isinstance(doc, dict) or doc.get("version") != 1:
        doc = {"version": 1, "servers": {}}
    servers = doc.get("servers")
    if not isinstance(servers, dict):
        servers = doc["servers"] = {}
    old = parse(doc, server)["windows"]
    drop = set(drop) - set(windows)
    merged = dict((n, g) for n, g in old.items() if n not in windows and n not in drop)
    merged.update(windows)
    extra = len(merged) - MAX_WINDOWS
    if extra > 0:                           # the oldest names not on the desk go first
        for n in [n for n in merged if n not in windows][:extra]:
            del merged[n]
    servers[server] = {
        "windows": dict((n, {"x": g[0], "y": g[1], "w": g[2], "h": g[3], "max": bool(g[4])})
                        for n, g in merged.items()),
        "z": [n for n in z if n in merged],
    }
    raw = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        try:
            fd = paths.open_private(tmp, os.O_WRONLY)
        except FileExistsError:
            os.unlink(tmp)                  # ours, from a run that died
            fd = paths.open_private(tmp, os.O_WRONLY)
        try:
            mv = memoryview(raw)
            while mv:
                mv = mv[os.write(fd, mv):]
        finally:
            os.close(fd)
        os.replace(tmp, p)
    except (OSError, paths.PathError) as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return "%s: %s" % (p, getattr(e, "strerror", None) or e)
    return None

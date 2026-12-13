"""Session resurrection (X7.3): what survives a reboot or ``kill-server``.

The server writes the shape of every session to
``<state dir>/resurrect/<server>.json`` (0600 in a 0700 directory, through
a temporary file and a rename): windows and their numbers, split structure
and ratios, per pane its directory (OSC 7 when the shell sent one, else
``/proc/<pid>/cwd``), its title and the command *declared* for it (a layout
file, or ``set-pane-command``; never a guess from the process list, never
what merely happened to be running: a pane without one comes back as a
shell in its directory). Scrollback is not saved.

When it writes: on a change of that model (layout, windows, titles, a
directory announced by OSC 7, a pane that ended, a session that was killed,
and Enter typed into a pane, which may have been a ``cd``), coalesced by
one timer of ``DEBOUNCE`` seconds that is armed by the first change and
gone after it fires (no periodic timer: nothing is armed while nothing
changes), and once more, with ``fsync``, when the server stops cleanly. An
unchanged snapshot is not written again.

A server that starts fresh moves the file it finds to
``<server>.saved.json`` (merged with an older one: the newer session of a
name wins), so its own writes never replace what has not been restored yet.
``conmux restore [NAME]`` (command ``restore``) rebuilds the saved sessions
that do not exist yet and removes them from that file; ``conmux new -A``
attaches to a session of that name, else restores it, else creates it. A
damaged file restores nothing, says so, and is set aside as
``<server>.saved.json.damaged``; it never stops the server.

The file is the layout-file format (``layouts.md``) in a ``sessions`` list;
see ``apps/conmux/docs/layouts.md``. A mixin of ``conmux.core.Server``
(``ResurrectCommands``) and its service (``Resurrect``).
"""
import json
import os
import stat
import time

from conmux import layouts
from conmux import paths
from conmux.commands import _THEME, CmdError, _argv, _bool

__all__ = ["Resurrect", "ResurrectCommands", "SavedSession", "ResurrectError", "read_file",
           "snapshot", "session_options", "merge", "FILE_VERSION", "DEBOUNCE", "MAX_SESSIONS",
           "directory"]

FILE_VERSION = 1
#: seconds between the first change and the write it causes
DEBOUNCE = 2.0
MAX_SESSIONS = 64
#: bytes of a saved file read
MAX_BYTES = 8 << 20


class ResurrectError(ValueError):
    """The saved file is damaged or not ours to read (the message says how)."""


def directory(state_dir):
    """``<state dir>/resurrect``, created 0700."""
    return paths.private_subdir(state_dir, "resurrect")


def current_path(d, name):
    return os.path.join(d, name + ".json")


def saved_path(d, name):
    return os.path.join(d, name + ".saved.json")


# ---- reading ------------------------------------------------------------------------
class SavedSession(object):
    """One saved session: ``name``, ``order`` (when it was last used:
    higher is newer), ``size``, ``remain`` (the remain-on-exit option),
    ``layout`` (the layout data as saved), ``specs`` (its windows) and
    ``theme`` (the theme option, or None)."""

    __slots__ = ("name", "order", "size", "remain", "layout", "specs", "theme")

    def __init__(self, name, order, size, remain, layout, specs, theme=None):
        self.name = name
        self.order = order
        self.size = size
        self.remain = remain
        self.layout = layout
        self.specs = specs
        self.theme = theme

    def options(self):
        out = {"remain-on-exit": self.remain}
        if self.theme:
            out["theme"] = self.theme
        return out

    def npanes(self):
        return sum(len(w.panes) for w in self.specs)


def _entry(e, where):
    if not isinstance(e, dict):
        raise ResurrectError("%s: not an object" % where)
    name = e.get("name")
    try:
        paths.valid_name(name)
    except paths.PathError as ex:
        raise ResurrectError("%s.name: %s" % (where, ex))
    order = e.get("order", 0)
    if type(order) is not int or order < 0:
        raise ResurrectError("%s.order: not a number" % where)
    size = e.get("size")
    if (not isinstance(size, list) or len(size) != 2
            or not all(type(v) is int and 1 <= v <= 4096 for v in size)):
        raise ResurrectError("%s.size: must be [cols, rows]" % where)
    opts = e.get("options", {})
    if not isinstance(opts, dict) or not isinstance(opts.get("remain-on-exit", False), bool):
        raise ResurrectError("%s.options: bad" % where)
    try:
        specs = layouts.parse(e.get("layout"), where + ".layout")
    except layouts.LayoutError as ex:
        raise ResurrectError(str(ex))
    theme = opts.get("theme")
    if not (isinstance(theme, str) and _THEME.match(theme)):
        theme = None                        # a bad theme is dropped, not the session
    return SavedSession(name, order, (size[0], size[1]), bool(opts.get("remain-on-exit", False)),
                        e["layout"], specs, theme)


def read_file(path):
    """``(data, [SavedSession])`` of a saved file. Raises ``ResurrectError``
    for anything wrong with it (missing is not wrong: ``FileNotFoundError``)."""
    try:
        # O_NONBLOCK: opening a FIFO planted at the path must not wait for a writer
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        raise
    except OSError as e:
        raise ResurrectError("cannot open %s: %s" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ResurrectError("%s is not a regular file" % path)
        if os.name == "posix" and (st.st_uid != os.getuid() or st.st_mode & 0o022):
            raise ResurrectError("%s is not yours alone: refused" % path)
        if st.st_size > MAX_BYTES:
            raise ResurrectError("%s is larger than %d MiB" % (path, MAX_BYTES >> 20))
        raw = b""
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            raw += b
            if len(raw) > MAX_BYTES:
                raise ResurrectError("%s is larger than %d MiB" % (path, MAX_BYTES >> 20))
    except OSError as e:
        raise ResurrectError("cannot read %s: %s" % (path, e.strerror or e))
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ResurrectError("%s is not valid JSON (%s)" % (path, e))
    if not isinstance(data, dict):
        raise ResurrectError("%s: not an object" % path)
    if data.get("version") != FILE_VERSION:
        raise ResurrectError("%s: version %r is not known (this conmux reads version %d)"
                             % (path, data.get("version"), FILE_VERSION))
    sess = data.get("sessions")
    if not isinstance(sess, list) or len(sess) > MAX_SESSIONS:
        raise ResurrectError("%s: sessions must be a list of at most %d" % (path, MAX_SESSIONS))
    out = []
    names = set()
    for i, e in enumerate(sess):
        s = _entry(e, "sessions[%d]" % i)
        if s.name in names:
            raise ResurrectError("%s: session %r twice" % (path, s.name))
        names.add(s.name)
        out.append(s)
    return data, out


# ---- writing ------------------------------------------------------------------------
def session_options(s):
    """The options of session ``s`` the file keeps: ``remain-on-exit`` and
    ``theme`` (when set)."""
    out = {"remain-on-exit": bool(s.options.get("remain-on-exit"))}
    theme = s.options.get("theme")
    if isinstance(theme, str) and _THEME.match(theme):
        out["theme"] = theme
    return out


def snapshot(srv, cwd_of=layouts.pane_cwd):
    """The data of the file for server ``srv``'s sessions."""
    sessions = []
    for s in sorted(srv.sessions, key=lambda s: s.used):
        if not s.windows:
            continue
        sessions.append({"name": s.name, "order": s.used, "size": list(s.size),
                         "options": session_options(s),
                         "layout": layouts.session_to_spec(s, cwd_of)})
    return {"version": FILE_VERSION, "server": srv.name, "sessions": sessions}


def _dump(data):
    return (json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8")


def write_atomic(d, name, raw, sync=False):
    """``d/name`` replaced by ``raw`` (0600, ``O_EXCL | O_NOFOLLOW`` on a
    temporary name, then a rename); ``sync``: ``fsync`` the file and the
    directory first/after."""
    path = os.path.join(d, name)
    tmp = os.path.join(d, ".%s.%d.tmp" % (name, os.getpid()))
    try:
        fd = paths.open_private(tmp, os.O_WRONLY)
    except FileExistsError:
        os.unlink(tmp)                          # ours from a crashed run
        fd = paths.open_private(tmp, os.O_WRONLY)
    try:
        try:
            mv = memoryview(raw)
            while mv:
                mv = mv[os.write(fd, mv):]
            if sync:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if sync:
        try:
            dfd = os.open(d, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass


def merge(newer, older):
    """The data of two saved files as one: every session of ``newer``, and
    those of ``older`` whose name ``newer`` does not have; ``order`` values
    of the older ones are lowered below the newer ones."""
    have = set(s["name"] for s in newer["sessions"])
    low = min([s.get("order", 0) for s in newer["sessions"]] or [0])
    extra = [dict(s) for s in older["sessions"] if s["name"] not in have]
    extra.sort(key=lambda s: s.get("order", 0))
    for i, s in enumerate(extra):
        s["order"] = max(0, low - len(extra) + i)
    out = dict(newer)
    out["sessions"] = extra + list(newer["sessions"])
    return out


class Resurrect(object):
    """The writer (see the module text)."""

    def __init__(self, srv):
        self.srv = srv
        self.timer = None
        self.last = None                # the bytes of the last file written
        self.dir = None
        self.failed = False             # a write failed (said once)
        self.writes = 0
        self.delay = DEBOUNCE
        try:
            self.delay = max(0.01, float(os.environ.get("CONMUX_RESURRECT_DELAY") or DEBOUNCE))
        except ValueError:
            pass

    def stats(self):
        return {"writes": self.writes, "armed": self.timer is not None, "delay": self.delay,
                "failed": self.failed}

    # ---- start ------------------------------------------------------------------
    def _dir(self):
        if self.dir is None and self.srv.state_dir is not None:
            try:
                self.dir = directory(self.srv.state_dir)
            except paths.PathError as e:
                if not self.failed:
                    self.failed = True
                    self.srv.log_error("no resurrection file: %s" % e)
        return self.dir

    def begin(self):
        """A server that starts fresh: what the last one left becomes the
        pending ``.saved.json`` (merged with an older one), so nothing this
        server writes replaces it."""
        d = self._dir()
        if d is None:
            return
        cur = current_path(d, self.srv.name)
        sav = saved_path(d, self.srv.name)
        try:
            if not os.path.lexists(cur):
                return
            try:
                new, _s = read_file(cur)
            except ResurrectError as e:
                self.srv.log_error("resurrect: %s: set aside" % e)
                os.replace(cur, cur + ".damaged")
                return
            if os.path.lexists(sav):
                try:
                    old, _s = read_file(sav)
                    new = merge(new, old)
                except ResurrectError as e:
                    self.srv.log_error("resurrect: %s: set aside" % e)
                    os.replace(sav, sav + ".damaged")
                write_atomic(d, os.path.basename(sav), _dump(new))
                os.unlink(cur)
            else:
                os.replace(cur, sav)
        except OSError as e:
            self.srv.log_error("resurrect: %s" % e)

    # ---- writing ----------------------------------------------------------------
    def dirty(self):
        """The model changed: write after ``DEBOUNCE`` seconds (one timer,
        armed by the first change)."""
        if self.timer is None and self.srv.state_dir is not None:
            self.timer = self.srv.loop.call_later(self.delay, self._fire)

    def _fire(self):
        self.timer = None
        self.write()

    def write(self, sync=False):
        """Write the snapshot now unless it equals the last one written."""
        d = self._dir()
        if d is None:
            return False
        name = self.srv.name
        try:
            data = snapshot(self.srv)
            if not data["sessions"]:
                self.last = None
                try:
                    os.unlink(current_path(d, name))
                except FileNotFoundError:
                    pass
                return True
            raw = _dump(data)
            if raw == self.last:
                return False
            write_atomic(d, name + ".json", raw, sync)
            self.last = raw
            self.writes += 1
            self.failed = False
            return True
        except OSError as e:
            if not self.failed:
                self.failed = True
                self.srv.log_error("resurrect: cannot write: %s" % (e.strerror or e))
            return False

    def final(self):
        """The server stops cleanly: cancel the timer, write at once."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self.write(sync=True)

    # ---- the pending file ---------------------------------------------------------
    def load_saved(self):
        """``(path, [SavedSession])`` of the pending file; ``([], None)``
        paths when there is none. A damaged one is set aside and raises
        ``ResurrectError``."""
        d = self._dir()
        if d is None:
            return None, []
        path = saved_path(d, self.srv.name)
        try:
            return path, read_file(path)[1]
        except FileNotFoundError:
            return path, []
        except ResurrectError:
            try:
                os.replace(path, path + ".damaged")
            except OSError:
                pass
            raise

    def drop(self, path, saved, done):
        """Rewrite the pending file without the sessions named in ``done``
        (removed when none is left)."""
        left = [s for s in saved if s.name not in done]
        try:
            if not left:
                os.unlink(path)
                return
            data = {"version": FILE_VERSION, "server": self.srv.name,
                    "sessions": [{"name": s.name, "order": s.order, "size": list(s.size),
                                  "options": s.options(), "layout": s.layout}
                                 for s in left]}
            write_atomic(os.path.dirname(path), os.path.basename(path), _dump(data))
        except OSError as e:
            self.srv.log_error("resurrect: %s" % e)


class ResurrectCommands(object):
    """``restore``, ``list-saved`` and ``set-pane-command`` (see the module
    text); ``new {attach: true}`` is ``attach_or_restore``."""

    def restore_sessions(self, names, env, cwd):
        """Rebuild the saved sessions called ``names`` (None: all) that do
        not exist yet. Returns ``(restored names, [{name, reason}], saved
        left)``; raises ``CmdError`` for a damaged file."""
        try:
            path, saved = self.resurrect.load_saved()
        except ResurrectError as e:
            self.log_error("resurrect: %s: nothing restored" % e)
            raise CmdError("failed", "the saved sessions file is damaged, nothing restored: %s"
                           % e)
        done, skipped = [], []
        for ss in sorted(saved, key=lambda x: x.order):
            if names is not None and ss.name not in names:
                continue
            if self.find_session(ss.name) is not None:
                skipped.append({"name": ss.name, "reason": "a session of that name exists"})
                continue
            try:
                s = self.create_session(ss.name, ss.size, None, env, cwd, specs=ss.specs)
            except CmdError as e:
                skipped.append({"name": ss.name, "reason": e.message})
                continue
            if ss.remain:
                s.options["remain-on-exit"] = True
            if ss.theme:
                s.options["theme"] = ss.theme
            fmp = getattr(self, "fmp", None)
            if fmp is not None:
                fmp.restored(s)                 # F6.1: file-manager panes get their models
            self.touch(s)
            done.append(ss.name)
        if names is not None:
            missing = [n for n in names if n not in [x.name for x in saved]]
            skipped.extend({"name": n, "reason": "no such saved session"} for n in missing)
        if done:
            self.resurrect.drop(path, saved, set(done))
            self.resurrect.dirty()
        return done, skipped, len(saved) - len(done)

    def cmd_restore(self, c, args):
        """``restore {cwd, env, names?: [session names]}`` -> ``{restored:
        [names], skipped: [{name, reason}], left}``: sessions saved by an
        earlier server (after a reboot or ``kill-server``) come back: their
        windows, layout, directories, titles and the commands declared for
        them (a pane without one is a shell). Scrollback is not restored. A
        saved session whose name is in use is skipped."""
        names = args.get("names")
        if names is not None:
            if (not isinstance(names, list) or len(names) > MAX_SESSIONS
                    or not all(isinstance(n, str) for n in names)):
                raise CmdError("bad-args", "names must be a list of session names")
        done, skipped, left = self.restore_sessions(names, args.get("env", []), args.get("cwd"))
        if not done and not skipped and not left:
            raise CmdError("failed", "nothing to restore")
        return {"restored": done, "skipped": skipped, "left": left}

    def cmd_list_saved(self, c, args):
        """``list-saved {}`` -> ``{sessions: [{name, windows, panes}]}``: the
        sessions ``restore`` would bring back."""
        try:
            _path, saved = self.resurrect.load_saved()
        except ResurrectError as e:
            raise CmdError("failed", "the saved sessions file is damaged: %s" % e)
        return {"sessions": [{"name": s.name, "windows": len(s.specs), "panes": s.npanes()}
                             for s in sorted(saved, key=lambda x: x.order)]}

    def cmd_set_pane_command(self, c, args):
        """``set-pane-command {pane?, command: [argv] | null}`` -> ``{pane,
        command}``: the program ``restore`` starts in this pane (null: a
        shell). It does not touch the program running now."""
        p = self._pane(c, args)
        if "command" not in args:
            raise CmdError("bad-args", "command is required (an argv list, or null)")
        argv = _argv(args)
        if argv is not None:
            try:
                layouts._argv(argv, "command")
            except layouts.LayoutError as e:
                raise CmdError("bad-args", str(e))
        p.restart = list(argv) if argv else None
        self._model_dirty = True            # the PTY host's copy of the model (X9.3)
        self.resurrect.dirty()
        return {"pane": p.id, "command": p.restart}

    # ---- new -A -----------------------------------------------------------------
    def attach_or_restore(self, c, args, name):
        """``new {attach: true}``: the session ``name`` (default: the most
        recent one) when it exists, else its saved copy, else None (the
        caller creates a new session)."""
        s = self.find_session(name) if name else self.recent_session()
        if s is None:
            try:
                self.restore_sessions([name] if name else None, args.get("env", []),
                                      args.get("cwd"))
            except CmdError:
                return None                 # damaged: logged, a new session is made
            s = self.find_session(name) if name else self.recent_session()
        return s

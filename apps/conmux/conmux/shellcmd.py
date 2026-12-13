"""Server side of shell integration (X7.4): the marks a pane's shell sent
(OSC 133, see ``conmux.shellint``) as commands and as the badge of the last
command in LAYOUT.

``track`` is called after a read of a pane that left new marks in its
emulator; ``prompt-mark`` and ``command-output`` answer the client's copy
mode (jump to the previous or next prompt, select a command's output);
``shell-state`` reports what the server knows. A pane whose shell sends no
marks has no state and every answer says so.

A mixin of ``conmux.core.Server`` (``ShellCommands``).
"""
from conmux import scriptsrv
from conmux import shellint
from conmux.commands import CmdError

__all__ = ["ShellCommands", "track", "badge"]


def track(srv, pane):
    """Take the marks that arrived in ``pane`` since the last call; returns
    the events (``shellint.ShellState.update``). A command that ended
    sends LAYOUT again (its badge)."""
    sh = pane.sh
    if sh is None:
        sh = pane.sh = shellint.ShellState()
    events = sh.update(pane.vt, srv.loop.clock())
    if pane.window is not None and any(e[0] == "D" for e in events):
        srv.send_layout(pane.window.session)
    return events


def badge(pane):
    """``{"status", "secs"}`` of the last command that ended in ``pane`` (the
    ``cmd`` key of its LAYOUT entry), or None."""
    sh = pane.sh
    if sh is None or sh.last is None:
        return None
    secs = sh.last["secs"]
    return {"status": sh.last["status"], "secs": round(secs, 3)}


class ShellCommands(object):
    """Commands of X7.4."""

    def cmd_prompt_mark(self, c, args):
        """``prompt-mark {pane?, line, dir: "prev" | "next"}`` -> ``{line}``:
        the absolute line of the previous (before ``line``) or next (after
        it) prompt (OSC 133 A), or ``null`` when there is none or the pane's
        shell sends no marks."""
        p = self._pane(c, args)
        line = _line(args, "line")
        d = args.get("dir")
        if d not in ("prev", "next"):
            raise CmdError("bad-args", 'dir must be "prev" or "next"')
        marks = p.vt.marks
        res = shellint.prompt_before(marks, line) if d == "prev" else shellint.prompt_after(marks, line)
        return {"pane": p.id, "line": res}

    def cmd_command_output(self, c, args):
        """``command-output {pane?, line?}`` -> ``{line0, line1, status,
        running, prompt}``: the output of the command whose prompt cycle
        holds ``line`` (default: the last one), as absolute lines. Error
        ``failed`` ("no marks in this pane") when the shell sends none."""
        p = self._pane(c, args)
        vt = p.vt
        if not vt.marks:
            raise CmdError("failed", "no marks in this pane (the shell does not send OSC 133)")
        end = vt.top + vt.cy
        line = _line(args, "line", end)
        r = shellint.command_range(vt.marks, line, end)
        if r is None:
            raise CmdError("failed", "no command output at line %d" % line)
        if r["running"]:
            l0, l1, truncated = r["c_line"], max(r["c_line"], end), False
        else:                       # the same definition as capture-pane --last-output
            l0, l1, _st, truncated = scriptsrv.output_range(p, r["d"])
        return {"pane": p.id, "prompt": r["prompt"], "line0": l0, "line1": l1,
                "status": r["status"], "running": r["running"], "truncated": truncated}

    def cmd_shell_state(self, c, args):
        """``shell-state {pane?}`` -> ``{marks: bool, running, last:
        {status, secs}|null, finished}``."""
        p = self._pane(c, args)
        sh = p.sh
        if sh is None:
            return {"pane": p.id, "marks": False, "running": False, "last": None, "finished": 0}
        return {"pane": p.id, "marks": True, "running": sh.running is not None,
                "last": sh.last, "finished": sh.finished}


def _line(args, key, default=None):
    v = args.get(key, default)
    if type(v) is not int or v < 0 or v > 1 << 40:
        raise CmdError("bad-args", "%s must be a line number" % key)
    return v

"""``conmux restore`` (X7.3) and ``conmux triggers`` (X7.5). No UI; imports nothing from console_ui.
"""
import os
import sys

from conmux import paths
from conmux import proto

__all__ = ["restore", "triggers"]


def _list_saved(server):
    """What ``restore`` would bring back, read from the files (no server
    needed): returns the exit status."""
    from conmux import resurrect
    try:
        d = resurrect.directory(paths.state_dir())
    except paths.PathError as e:
        sys.stderr.write("conmux: %s\n" % e)
        return 1
    seen = {}
    status = 0
    for label, path in (("saved", resurrect.saved_path(d, server)),
                        ("last run", resurrect.current_path(d, server))):
        try:
            _data, sess = resurrect.read_file(path)
        except FileNotFoundError:
            continue
        except resurrect.ResurrectError as e:
            sys.stderr.write("conmux: %s\n" % e)
            status = 1
            continue
        for s in sess:
            seen.setdefault(s.name, (label, s))
    if not seen:
        sys.stdout.write("no saved sessions for server %s\n" % server)
        return status
    for name, (label, s) in sorted(seen.items(), key=lambda kv: kv[1][1].order):
        n = len(s.specs)
        sys.stdout.write("%s: %d window%s, %d pane%s (%s)\n" % (
            name, n, "" if n == 1 else "s", s.npanes(), "" if s.npanes() == 1 else "s", label))
    return status


def restore(server, names, list_only):
    """Start the server when it is not running, bring back the saved
    sessions called ``names`` (all when empty) and print what came back;
    the sessions are then there to ``conmux attach``."""
    if list_only:
        return _list_saved(server)
    from conmux import client, control
    try:
        client._start_server(server)
    except paths.PathError as e:
        sys.stderr.write("conmux: %s\n" % e)
        return 1
    args = proto.spawn_args()
    if names:
        args["names"] = list(names)

    def go(c):
        try:
            res = c.command("restore", args)
        except control.ControlError as e:
            sys.stderr.write("conmux: %s\n" % (e.message or e.code))
            return 1
        for n in res.get("restored", ()):
            sys.stdout.write("restored %s\n" % n)
        for s in res.get("skipped", ()):
            sys.stdout.write("skipped %s: %s\n" % (s.get("name"), s.get("reason")))
        left = res.get("left", 0)
        if left:
            sys.stdout.write("%d more saved: conmux restore NAME\n" % left)
        if res.get("restored"):
            sys.stdout.write("attach with: conmux attach -t %s\n" % res["restored"][-1])
        return 0 if res.get("restored") else 1
    return control._run(server, go)


def triggers(server, check):
    """List the triggers of a running server (``check``: only read the file
    and report whether it is valid, no server needed)."""
    from conmux import control, monitors
    if check:
        try:
            tr = monitors.load_config()
        except monitors.TriggerError as e:
            sys.stderr.write("conmux: %s\n" % e)
            return 1
        sys.stdout.write("%s: %d trigger%s, valid\n" % (
            monitors.config_path(), len(tr), "" if len(tr) == 1 else "s"))
        return 0

    def go(c):
        res = c.command("trigger-list")
        if res.get("config_error"):
            sys.stdout.write("%s: INVALID, none of its triggers are active: %s\n"
                             % (res.get("file"), res["config_error"]))
        if not res["triggers"]:
            sys.stdout.write("no triggers (file: %s)\n" % res.get("file"))
        for t in res["triggers"]:
            sys.stdout.write("%s [%s] /%s/ %s: matched %d, acted %d, suppressed %d\n" % (
                t["name"], t["source"], t["match"],
                ",".join(a[0] for a in t["actions"]), t["matched"], t["fired"], t["suppressed"]))
        return 0
    return control._run(server, go)

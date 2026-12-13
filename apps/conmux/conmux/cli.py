"""Command line: argument parsing, the platform guard, the nested guard and
the dispatch table. Imports no UI module and no console_ui; the modules in
DISPATCH are imported only when their command runs.
"""
import argparse
import importlib
import os
import sys

from conmux import __version__
from conmux import paths
from conmux import safe

PROG = "conmux"

# command -> (module, function, argument builder). The one place later groups
# look at: fill in the functions, keep the signatures.
DISPATCH = {
    "new": ("conmux.client", "new_session",
            lambda a: (a.server, a.session, a.force, a.layout, a.attach_or_restore)),
    "attach": ("conmux.client", "attach",
               lambda a: (a.server, a.target, a.read_only, a.force, a.ssh, a.ssh_opts, a.no_status)),
    "desk": ("conmux.desk", "run",
             lambda a: (a.server,)),
    # X7.13: the remote half of attach --ssh; no UI module, no protocol code
    "proxy": ("conmux.proxy", "run",
              lambda a: (a.server, a.start)),
    "ls": ("conmux.scripting", "list_sessions",
           lambda a: (a.server, a.json)),
    "kill-session": ("conmux.control", "kill_session",
                     lambda a: (a.server, a.target)),
    "kill-server": ("conmux.control", "kill_server",
                    lambda a: (a.server,)),
    "upgrade": ("conmux.control", "upgrade",
                lambda a: (a.server,)),
    "layouts": ("conmux.layoutcli", "list_layouts",
                lambda a: (a.show,)),
    "save-layout": ("conmux.layoutcli", "save_layout",
                    lambda a: (a.server, a.name, a.target, a.session_layout, a.force_save)),
    "triggers": ("conmux.restorecli", "triggers",
                 lambda a: (a.server, a.check)),
    "restore": ("conmux.restorecli", "restore",
                lambda a: (a.server, a.names, a.list_only)),
    "shell-init": ("conmux.shellint", "print_snippet",
                   lambda a: (a.shell,)),
    "replay": ("conmux.player", "replay",
               lambda a: (a.file, a.export_cast, a.v3, a.export_text, a.speed, a.idle_cap)),
    # X7.9 scripting: none of these imports a UI module (conmux.scripting)
    "send-keys": ("conmux.scripting", "send_keys",
                  lambda a: (a.server, a.target, a.keys, a.literal)),
    "capture-pane": ("conmux.scripting", "capture_pane",
                     lambda a: (a.server, a.target, a.start, a.end, a.ansi, a.last_output)),
    "list-panes": ("conmux.scripting", "list_panes",
                   lambda a: (a.server, a.target, a.all, a.json, a.procs)),
    "list-windows": ("conmux.scripting", "list_windows",
                     lambda a: (a.server, a.target, a.all, a.json)),
    "list-sessions": ("conmux.scripting", "list_sessions",
                      lambda a: (a.server, a.json)),
    "control": ("conmux.scripting", "control_mode",
                lambda a: (a.server, a.read_only)),
    "stats": ("conmux.stats", "cli",
              lambda a: (a.server, a.json, a.interval)),
    # X7.1 popups
    "popup": ("conmux.popupcli", "popup",
              lambda a: (a.server, a.target, a.width, a.height, a.keep, a.argv, a.x, a.y)),
    "search": ("conmux.scripting", "search",
               lambda a: (a.server, a.pattern, a.json, a.literal, a.ignore_case, a.recordings,
                          a.target, a.max, a.budget)),
    # X5.4 / F8.3 field test: no UI module (the clients it starts are processes of their own)
    "fieldtest": ("conmux.fieldtest", "cli",
                  lambda a: (a.ft_server, a.action, a.config, a.hold, a.report, a.demo)),
}

# Commands that refuse to run inside a pane (CONMUX set) unless --force.
NESTED_GUARDED = ("new", "attach", "desk")


def _name(text):
    try:
        return paths.valid_name(text)
    except paths.PathError as e:
        raise argparse.ArgumentTypeError(str(e))


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-L", dest="server", metavar="SERVER", type=_name,
                        default=paths.DEFAULT_NAME,
                        help="server name (default: %(default)s); each server has its own socket")

    p = argparse.ArgumentParser(
        prog=PROG,
        description="A terminal multiplexer built on console_ui (Linux only).",
        epilog="Sessions live in a server that outlives the terminal; detach and attach again later.",
    )
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    s = sub.add_parser("new", parents=[common], help="create a session and attach to it")
    s.add_argument("-s", dest="session", metavar="NAME", type=_name, help="session name")
    s.add_argument("--force", action="store_true", help="allow inside a conmux pane (nesting)")
    s.add_argument("--layout", metavar="NAME", type=_name,
                   help="create the windows of layout file ~/.config/conmux/layouts/NAME.json")
    s.add_argument("-A", dest="attach_or_restore", action="store_true",
                   help="attach to the session called -s NAME (default: the last one) if it "
                        "exists, else restore it from the saved sessions, else create it")

    s = sub.add_parser("attach", parents=[common], help="attach to a session")
    s.add_argument("-t", dest="target", metavar="NAME", type=_name, help="session to attach to (default: the last one)")
    s.add_argument("-r", dest="read_only", action="store_true", help="read-only: input is not sent")
    s.add_argument("--force", action="store_true", help="allow inside a conmux pane (nesting)")
    s.add_argument("--ssh", metavar="[USER@]HOST", type=_host,
                   help="attach to the server on another machine: the client runs here, "
                        "'ssh HOST conmux proxy' carries the protocol (extra ssh options after --)")
    s.add_argument("ssh_opts", nargs="*", metavar="SSH_OPTION",
                   help="with --ssh, after --: options for ssh (for example -p 2222)")
    s.add_argument("--no-status", action="store_true",
                   help="no status line: the panes take the whole terminal; messages and the marks "
                        "(prefix, copy, sync, read-only, recording) are drawn over the last line while they last "
                        "(not with --ssh)")

    s = sub.add_parser("desk", parents=[common],
                       help="every session as a live window on one screen, run with menus and "
                            "the mouse (sessions, splits, tabs, zoom, theme, copy and paste between "
                            "windows, tile, cascade); F12 opens the menu, every other key goes to "
                            "the window; with no server it opens empty and New session starts one")
    s.add_argument("--force", action="store_true",
                   help="allow inside a conmux pane (the session it runs in is left out)")

    s = sub.add_parser("proxy", parents=[common],
                       help="copy stdin and stdout to the server socket (the remote side of attach --ssh)")
    s.add_argument("--start", action="store_true", help="start the server when none is running")

    s = sub.add_parser("ls", parents=[common], help="list sessions")
    s.add_argument("--json", action="store_true", help="a JSON array instead of text")

    s = sub.add_parser("restore", parents=[common],
                       help="bring back saved sessions (after a reboot or kill-server)")
    s.add_argument("names", metavar="NAME", nargs="*", type=_name,
                   help="sessions to restore (default: all that were saved)")
    s.add_argument("--list", dest="list_only", action="store_true",
                   help="only list what was saved (no server is started)")

    s = sub.add_parser("triggers", parents=[common],
                       help="list the output triggers of a running server, or check the triggers file")
    s.add_argument("--check", action="store_true",
                   help="only read ~/.config/conmux/triggers.json and say whether it is valid")

    s = sub.add_parser("shell-init",
                       help="print the shell snippet that emits prompt marks (OSC 133) and the directory (OSC 7)")
    s.add_argument("shell", choices=("bash", "zsh"), help="your shell; source the output from its rc file")

    s = sub.add_parser("layouts", help="list the layout files (~/.config/conmux/layouts) and check them")
    s.add_argument("show", metavar="NAME", nargs="?", type=_name,
                   help="print the windows of this layout file")

    s = sub.add_parser("save-layout", parents=[common],
                       help="save the active window of a session as a layout file")
    s.add_argument("name", metavar="NAME", type=_name, help="layout file name")
    s.add_argument("-t", dest="target", metavar="SESSION", type=_name,
                   help="session (default: the last one)")
    s.add_argument("--session", dest="session_layout", action="store_true",
                   help="save every window of the session")
    s.add_argument("--force", dest="force_save", action="store_true",
                   help="replace an existing file")

    s = sub.add_parser("kill-session", parents=[common], help="kill a session")
    s.add_argument("-t", dest="target", metavar="NAME", type=_name, help="session to kill")

    sub.add_parser("kill-server", parents=[common], help="stop the server and every session in it")

    sub.add_parser("upgrade", parents=[common],
                   help="restart the server on the code installed now, keeping panes and clients")

    s = sub.add_parser("replay", help="play a recording (.cmrec or asciicast .cast)")
    s.add_argument("file", metavar="FILE", help="recording to play")
    s.add_argument("--export-cast", metavar="OUT", help="write it as asciicast (v2) instead of playing")
    s.add_argument("--v3", action="store_true", help="with --export-cast: asciicast v3")
    s.add_argument("--export-text", metavar="OUT", help="write its text (lines as they scrolled, then the last screen)")
    s.add_argument("--speed", type=float, default=1.0, help="playback speed, 0.25 to 16 (default 1)")
    s.add_argument("--idle-cap", type=float, default=2.0, metavar="SECS",
                   help="longest wait between two records while playing (default 2; 0: none)")

    # ---- scripting (X7.9) ----
    s = sub.add_parser("send-keys", parents=[common],
                       help="send keys and text to a pane (key names as console_ui spells them)")
    s.add_argument("-t", dest="target", metavar="TARGET",
                   help="pane: session:window.pane, %%ID (default: the pane this runs in)")
    s.add_argument("-l", dest="literal", action="store_true", help="send every argument as text")
    s.add_argument("keys", nargs="+", metavar="KEY",
                   help="a key name (ENTER, CTRL_C, F5, ALT_x ...) or text; arguments are sent "
                        "one after the other, with nothing between them")

    s = sub.add_parser("capture-pane", parents=[common],
                       help="print a pane's text (wrapped lines joined)")
    s.add_argument("-t", dest="target", metavar="TARGET", help="pane (see send-keys)")
    s.add_argument("-S", dest="start", metavar="LINE", type=_line,
                   help="first line: 0 is the top visible row, negative is history, - the oldest")
    s.add_argument("-E", dest="end", metavar="LINE", type=_line,
                   help="last line (default the last visible row; - the same)")
    s.add_argument("--ansi", action="store_true", help="keep colours and attributes (SGR only)")
    s.add_argument("-p", "-J", dest="tmux_flags", action="store_true",
                   help="accepted for tmux habits: the text is always printed, wrapped lines always joined")
    s.add_argument("--last-output", action="store_true",
                   help="the output of the last finished command (needs OSC 133 shell integration)")

    s = sub.add_parser("list-panes", parents=[common], help="list panes")
    s.add_argument("-t", dest="target", metavar="SESSION", help="session (default: the last used)")
    s.add_argument("-a", dest="all", action="store_true", help="every session")
    s.add_argument("--json", action="store_true", help="a JSON array instead of text")
    s.add_argument("--procs", action="store_true",
                   help="with the process tree of each pane (CPU, RSS, command line, from /proc)")

    s = sub.add_parser("list-windows", parents=[common], help="list windows")
    s.add_argument("-t", dest="target", metavar="SESSION", help="session (default: the last used)")
    s.add_argument("-a", dest="all", action="store_true", help="every session")
    s.add_argument("--json", action="store_true", help="a JSON array instead of text")

    s = sub.add_parser("list-sessions", parents=[common], help="list sessions (as ls)")
    s.add_argument("--json", action="store_true", help="a JSON array instead of text")

    s = sub.add_parser("control", parents=[common],
                       help="control mode: JSON requests on stdin, JSON answers and events on stdout")
    s.add_argument("--read-only", dest="read_only", action="store_true",
                   help="refuse every command that changes something")

    s = sub.add_parser("stats", parents=[common],
                       help="what the server measures: per pane and per client, RSS")
    s.add_argument("--json", action="store_true", help="the raw sample and the rates as JSON")
    s.add_argument("--interval", type=_secs, default=0.0, metavar="SECS",
                   help="take two samples SECS apart and show rates (default: averages since each pane started)")

    s = sub.add_parser("popup", parents=[common], add_help=False,
                       help="run a command in a floating pane that closes when it ends")
    s.add_argument("--help", action="help", help="show this help and exit")
    s.add_argument("-t", dest="target", metavar="TARGET",
                   help="a pane of the window to float above (default: the pane this runs in, "
                        "else the last used session's active window)")
    s.add_argument("-w", dest="width", metavar="W", type=_size,
                   help="width of the command's screen in cells, or a share of the window "
                        "(50%%); default 80%%")
    s.add_argument("-h", dest="height", metavar="H", type=_size,
                   help="height of the command's screen in cells, or a share of the window; "
                        "default 70%%")
    s.add_argument("-x", dest="x", metavar="X", type=_cell, help="column of the left edge (default: centred)")
    s.add_argument("-y", dest="y", metavar="Y", type=_cell, help="row of the top edge (default: centred)")
    s.add_argument("-E", dest="keep", action="store_true",
                   help="keep the popup open when the command fails, so its output can be read")
    s.add_argument("argv", nargs="*", metavar="COMMAND",
                   help="the command and its arguments, after -- (default: a shell)")

    s = sub.add_parser("search", parents=[common],
                       help="search the history of every pane (and the recordings) for a regex")
    s.add_argument("pattern", metavar="PATTERN", help="a regular expression, matched per line")
    s.add_argument("-F", dest="literal", action="store_true", help="PATTERN is plain text")
    s.add_argument("-i", dest="ignore_case", action="store_true", help="ignore case")
    s.add_argument("--recordings", action="store_true", help="also search the recordings in the state dir")
    s.add_argument("-t", dest="target", metavar="SESSION", help="only this session")
    s.add_argument("--max", type=int, default=200, metavar="N", help="at most N results (default 200, up to 2000)")
    s.add_argument("--budget", type=_secs, default=5.0, metavar="SECS",
                   help="stop after SECS seconds (default 5, up to 30)")
    s.add_argument("--json", action="store_true", help="the whole answer as JSON")

    s = sub.add_parser("fieldtest",
                       help="the field test: your workloads through detach, a dropped client "
                            "and reattach (apps/conmux/docs/fieldtest.md)")
    s.add_argument("action", nargs="?", choices=("run", "check", "example"), default="check",
                   help="run the test, check the configuration (default; starts nothing) or "
                        "print a commented example configuration")
    s.add_argument("-c", dest="config", metavar="FILE",
                   help="configuration (default ~/.config/conmux/fieldtest.json)")
    s.add_argument("-L", dest="ft_server", metavar="SERVER", type=_name,
                   help="server name (default: the configuration's \"server\")")
    s.add_argument("--hold", type=_hold, metavar="SECS",
                   help="seconds the clients stay away (default: the configuration's \"hold\")")
    s.add_argument("--report", metavar="FILE",
                   help="the text report (the JSON goes beside it; default "
                        "~/.local/state/conmux/fieldtest/DATE.txt)")
    s.add_argument("--demo", action="store_true",
                   help="with run: stand-in workloads instead of the configuration (a dry run)")
    return p


def _hold(text):
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of seconds")
    if not 0 <= v <= 7 * 86400:
        raise argparse.ArgumentTypeError("0 to 604800 seconds")
    return v


def _host(text):
    from conmux import sshlink
    try:
        return sshlink.valid_host(text)
    except sshlink.SshError as e:
        raise argparse.ArgumentTypeError(str(e))


def _secs(text):
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of seconds")
    if not 0 <= v <= 600:
        raise argparse.ArgumentTypeError("0 to 600 seconds")
    return v


def _size(text):
    from conmux import popupcli
    try:
        return popupcli.size_arg(text)
    except ValueError:
        raise argparse.ArgumentTypeError("cells (80) or a share (50%)")


def _cell(text):
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of cells")
    if not 0 <= v <= 4096:
        raise argparse.ArgumentTypeError("0 to 4096")
    return v


def _line(text):
    if text == "-":
        return text
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a line number or -")


def _dispatch(args):
    modname, funcname, build = DISPATCH[args.command]
    func = getattr(importlib.import_module(modname), funcname)
    return func(*build(args))


def main(argv=None):
    """Run conmux; return the exit status (0 ok, 1 refused, 2 not built yet)."""
    parser = build_parser()
    args = parser.parse_args(argv)  # --help and usage errors exit here, on any platform
    if getattr(args, "ssh_opts", None) and not args.ssh:
        parser.error("unexpected arguments %s (ssh options go after --ssh HOST and --)" % " ".join(args.ssh_opts))
    if getattr(args, "no_status", False) and args.ssh:
        parser.error("--no-status does not work with --ssh")
    if not sys.platform.startswith("linux"):
        print("conmux: Linux only", file=sys.stderr)
        return 1
    if (args.command in NESTED_GUARDED and os.environ.get("CONMUX") and not args.force
            and not getattr(args, "ssh", None)):    # another machine's server is no nesting
        print("conmux: already inside a conmux pane (CONMUX is set); use --force to nest", file=sys.stderr)
        return 1
    try:
        status = _dispatch(args)
    except NotImplementedError as e:
        print("conmux: %s" % e, file=sys.stderr)
        return 2
    except paths.PathError as e:
        print("conmux: %s" % e, file=sys.stderr)
        return 1
    except safe.OutputClosed:
        # whoever reads our output (less, head) went away: that is not an error
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 0
    return status or 0

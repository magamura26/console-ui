"""``conmux popup [-t TARGET] [-w W] [-h H] [-x X] [-y Y] [-E] [--] COMMAND...``
(X7.1): run a command in a floating pane above the layout; the pane closes
when the command ends, with ``-E`` only after a successful end (a command
that fails leaves its output to read until the pane is closed).

``-w`` and ``-h`` are the size of the command's screen in cells, or a share
of the window as an outer size (``50%``); the default is 80% by 70%, centred.
The command starts in the directory this process runs in, with the
environment variables a pane takes from its client. It is never run through
a shell. Imports no UI module and nothing of the server.
"""
import re

from conmux import control
from conmux import proto
from conmux.scripting import default_target

__all__ = ["popup", "size_arg"]

_SIZE = re.compile(r"\A([0-9]{1,4}|[0-9]{1,3}%)\Z")


def size_arg(text):
    """An ``argparse`` type for ``-w`` / ``-h``: ``80`` (cells, an int) or
    ``50%`` (kept as text); ``ValueError`` otherwise."""
    if not _SIZE.match(text):
        raise ValueError(text)
    return text if text.endswith("%") else int(text)


def popup(server, target, width, height, keep, command, x=None, y=None):
    """Create the popup; returns the exit status."""
    args = proto.spawn_args()
    t = default_target(server, target)
    if t:
        args["pane"] = t
    if command:
        args["command"] = list(command)
    if width is not None:
        args["w"] = width
    if height is not None:
        args["h"] = height
    if x is not None:
        args["x"] = x
    if y is not None:
        args["y"] = y
    if keep:
        args["keep"] = True

    def go(c):
        c.command("popup", args)
        return 0
    return control._run(server, go)

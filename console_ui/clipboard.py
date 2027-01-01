"""
clipboard.py — copy text to the user's clipboard through the terminal.

OSC 52 (``ESC ] 52 ; c ; <base64> ESC \\``) asks the terminal emulator to
set its clipboard; xterm (with ``allowWindowOps``), kitty, WezTerm, foot,
Alacritty, iTerm2, Windows Terminal and tmux (``set-clipboard on``) honour
it, and because the *local* terminal acts on it the copy works over SSH.
A terminal that does not support it ignores the sequence. Mouse tracking
disables native drag-selection, which is why the runtime needs this.

``copy(text, write=None)`` writes the sequence through ``write`` (default
``sys.stdout.write``); payloads above ``MAX_BYTES`` (100 KB, past what most
terminals accept) are silently dropped and ``copy`` returns False.
``App.copy(text)`` routes it through the App's transport and toasts.
"""
import sys

from . import _lazy

__all__ = ["copy", "sequence", "MAX_BYTES"]

MAX_BYTES = 100 * 1024


def sequence(text):
    """The OSC 52 string that puts ``text`` on the clipboard, or None when
    the UTF-8 payload exceeds ``MAX_BYTES``. What UTF-8 cannot hold (a part of
    a file name that is not Unicode) becomes ``?``."""
    data = str(text).encode("utf-8", "replace")
    if len(data) > MAX_BYTES:
        return None
    import base64
    return "\x1b]52;c;%s\x1b\\" % base64.b64encode(data).decode("ascii")


def copy(text, write=None):
    """Emit OSC 52 for ``text`` through ``write`` (default sys.stdout.write).
    Returns True when the sequence was written, False for an oversize
    payload (nothing is written then)."""
    seq = sequence(text)
    if seq is None:
        return False
    if write is None:
        write = sys.stdout.write
    write(seq)
    return True


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"base64": ("base64", None)})

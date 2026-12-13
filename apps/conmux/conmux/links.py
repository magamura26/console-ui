"""OSC 8 hyperlinks: what a pane's link may become in the client.

A pane's program chooses its link targets (``ESC ] 8 ; ; URL ST``), so a
target is hostile input: ``javascript:``, ``data:``, a custom handler
scheme or an ``ssh://`` URL must never be opened, and the URL itself may
carry control characters meant for the user's terminal. Every place that
opens a link or shows one to the user goes through this module:

    links.allowed("https://example.org/x")      # True
    links.shown("http://a\\x1b]0;x\\x07b")       # text safe to display
    links.open_link(url, confirm, opener)        # confirm(shown) first
    links.open_default(url, copy)                # the opener the client uses

Only ``http``, ``https`` and ``file`` are opened (security checklist), and
only after ``confirm`` returned true for the URL as it is shown. Standard
library only, no console_ui (the server may use it to filter what it
exposes).
"""
import re
import shutil
import subprocess

__all__ = ["SCHEMES", "MAX_URL", "MAX_OPEN", "allowed", "shown", "open_link", "open_default",
           "have_opener", "Refused"]

#: schemes a link may open
SCHEMES = ("http", "https", "file")
#: longest URL considered (the emulator caps an OSC 8 body at 4 KiB)
MAX_URL = 4096
#: longest URL ``open_link`` opens: the confirmation shows the whole URL, so
#: it must fit there
MAX_OPEN = 1000

_SCHEME = re.compile(r"\A([A-Za-z][A-Za-z0-9+.-]*):")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class Refused(ValueError):
    """The link was not opened: ``reason`` says why (shown to the user)."""

    def __init__(self, reason):
        ValueError.__init__(self, reason)
        self.reason = reason


def _scheme(url):
    m = _SCHEME.match(url)
    return m.group(1).lower() if m else None


def allowed(url):
    """True when ``url`` may be opened: a ``str`` of at most ``MAX_URL``
    characters, no control characters or spaces, scheme ``http``/``https``
    with a host, or ``file``."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL:
        return False
    if _CONTROL.search(url) or " " in url:
        return False
    scheme = _scheme(url)
    if scheme not in SCHEMES:
        return False
    rest = url[len(scheme) + 1:]
    if scheme in ("http", "https"):
        return rest.startswith("//") and len(rest) > 2 and rest[2] not in "/?#"
    return True


def shown(url, limit=200):
    """``url`` as it may be displayed: control characters as ``\\xNN``,
    cut to ``limit`` characters with an ellipsis."""
    if not isinstance(url, str):
        url = repr(url)
    text = _CONTROL.sub(lambda m: "\\x%02x" % ord(m.group()), url)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def open_link(url, confirm, opener):
    """Open ``url`` with ``opener(url)`` when it is allowed and
    ``confirm(shown(url))`` (the user saw the URL) returns true. Raises
    ``Refused`` otherwise; ``opener`` never sees a refused URL."""
    if not allowed(url):
        raise Refused("link not opened: only %s links open (%s)"
                      % (", ".join(SCHEMES), shown(url, 80)))
    if len(url) > MAX_OPEN:
        raise Refused("link not opened: the URL is longer than %d characters (%s...)"
                      % (MAX_OPEN, shown(url, 40)))
    if not confirm(shown(url, MAX_OPEN)):
        raise Refused("link not opened")
    opener(url)
    return url


#: children started by ``open_default``, reaped on the next call (no zombies, no thread)
_children = []


def have_opener(which=shutil.which):
    """True when ``xdg-open`` is there."""
    return which("xdg-open") is not None


def open_default(url, copy, which=shutil.which, popen=subprocess.Popen):
    """Open an allowed ``url``: with ``xdg-open`` when it is installed
    (started with the URL as one list argument, never through a shell, in
    its own session, its output discarded), else ``copy(url)`` puts it on the
    clipboard. Returns the message to show. Call it only after
    ``open_link`` accepted the URL (it is the ``opener`` of ``open_link``)."""
    if not allowed(url) or len(url) > MAX_OPEN:
        raise Refused("link not opened: %s" % shown(url, 80))
    _children[:] = [c for c in _children if c.poll() is None]
    exe = which("xdg-open")
    if exe:
        try:
            _children.append(popen([exe, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, close_fds=True,
                                   start_new_session=True))
            return "opened: %s" % shown(url, 60)
        except OSError:
            pass
    copy(url)
    return "no xdg-open: link copied to the clipboard"

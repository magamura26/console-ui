"""Text that came from a pane (titles, lines, process names, file names) is
data. These helpers make it safe to print and to put in JSON; standard
library only, so the command line imports them without loading anything else.

    visible(text)        control characters (C0, DEL, C1, U+2028/9, bidi
                         overrides) and lone surrogates replaced by visible
                         stand-ins: control pictures for C0 and DEL, U+FFFD
    scrub(obj)           the same lone-surrogate replacement over a JSON value
    dumps(obj)           one line of JSON, ASCII only, valid for any input
    only_sgr(text)       text in which the only escape sequences left are SGR
"""
import json
import re

__all__ = ["visible", "scrub", "dumps", "only_sgr", "write_text", "OutputClosed"]

#: characters that never reach a terminal as they are (newline optional)
_BAD = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f  ‪-‮⁦-⁩"
                  "\ud800-\udfff]")
_BAD_LINE = re.compile("[\x00-\x1f\x7f-\x9f  ‪-‮⁦-⁩"
                       "\ud800-\udfff]")
_SURROGATE = re.compile("[\ud800-\udfff]")
_SGR = re.compile(r"(\x1b\[[0-9;:]*m)")


def _stand_in(m):
    o = ord(m.group())
    if o < 0x20:
        return chr(0x2400 + o)
    if o == 0x7f:
        return "␡"
    return "�"


def visible(text, keep_newline=False):
    """``text`` with every control character made visible; newlines stay
    when ``keep_newline``."""
    if not text:
        return text
    return (_BAD if keep_newline else _BAD_LINE).sub(_stand_in, text)


def scrub(obj):
    """``obj`` (JSON data) with lone surrogates in every string, and in
    every key, replaced by U+FFFD."""
    if isinstance(obj, str):
        return _SURROGATE.sub("�", obj)
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, dict):
        return dict((scrub(k) if isinstance(k, str) else k, scrub(v)) for k, v in obj.items())
    return obj


def dumps(obj):
    """One line of ASCII JSON for ``obj``."""
    return json.dumps(scrub(obj), ensure_ascii=True, separators=(",", ":"))


def only_sgr(text):
    """``text`` with every control character but newline and every escape
    sequence but SGR (``ESC [ ... m``) made visible."""
    out = []
    for i, part in enumerate(_SGR.split(text)):
        out.append(part if i & 1 else visible(part, keep_newline=True))
    return "".join(out)


class OutputClosed(Exception):
    """Whoever reads our output (``less``, ``head``) went away."""


def write_text(stream, text):
    """``text`` to ``stream`` as UTF-8 bytes whatever the locale says;
    ``OutputClosed`` when the reader is gone."""
    try:
        buf = getattr(stream, "buffer", None)
        if buf is not None:
            stream.flush()
            buf.write(text.encode("utf-8", "replace"))
            buf.flush()
        else:
            stream.write(text)
            stream.flush()
    except BrokenPipeError:
        raise OutputClosed() from None

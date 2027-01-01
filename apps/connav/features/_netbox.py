"""What a NetBox session file has: the sessions, and what of them ConNAV takes.

No screen and no file is touched here: ``read`` takes the bytes that the engine
read (``features._import`` has the dialogs). The form of the file, by the sources
of NetBox (the repository Far-NetBox, folder ``src``):

- ``NetBox/XmlStorage.cpp``, ``TXmlStorage``: the root ``NetBox`` with an attribute
  ``version``, read from 2.0 on; in it ``Sessions`` with one ``Session`` for each,
  which has its name in the attribute ``name``. A value is a child element with a
  text. ``WriteBool`` writes "Yes" and "No", ``WriteInteger`` decimal digits.
- ``base/Common.cpp``, ``MungeStr`` and ``UnMungeStr``: in a name ``%XX`` stands for a
  byte. A name that is not plain ASCII is UTF-8 behind a byte order mark
  (``core/HierarchicalStorage.cpp``). ``/`` parts folders.
- ``core/SessionData.cpp``, ``TSessionData::DoLoad`` and ``DoSave``: the names of the
  values, and what a value that is missing means. ``FSProtocol`` is written as a
  word (``FSProtocolNames``: "SCP", "SFTP (SCP)", "SFTP", "FTP", "WebDAV", "S3"); the
  number of the same list is taken here too. ``Ftps``: 0 none, 1 implicit, 2 and 3
  explicit. ``PingInterval`` is minutes, ``PingIntervalSecs`` the seconds on top, and
  nothing is sent unless ``PingType`` is set.

What the file says is not trusted. One of more than ``MAX_FILE`` bytes is refused. So is
one that is not UTF-8 or has a NUL: in UTF-16, which a parser may find out by itself,
the search that follows would see nothing. So is one with a ``<!DOCTYPE`` or
``<!ENTITY`` in it: that is where an XML file can grow while it is read. All of this is
looked at before the parser has a byte of the file. A session whose host, user or
folder has a control character is not taken.

A password in the file is scrambled, which hides nothing. So it is never part of what
``read`` returns, only whether there is one; ``passwords`` gives the texts, one at a
time, to the one caller that hands them to the engine.
"""
import collections
import re
import xml.etree.ElementTree

from .. import text

__all__ = ["MAX_FILE", "READY", "UNREADABLE", "UNSUPPORTED", "Found", "Refused", "passwords",
           "read"]

#: Bytes of a file, as NetBox itself has it.
MAX_FILE = 1 << 20
#: Sessions of one file.
MAX_SESSIONS = 1000
#: Characters of a name, and of the name of an element in a message.
LONGEST, WORD = 200, 40
#: Names of elements that were left out, in one message.
MAX_LEFT = 100
#: Bytes of the text of one value. The longest that is taken is a path.
MAX_VALUE = 8192
#: What can be done with a session of the file.
READY, UNSUPPORTED, UNREADABLE = "ready", "unsupported", "unreadable"

#: ``FSProtocol``, its word or its number, and the kind of session it is here.
_KINDS = {"": "sftp", "scp": "scp", "sftp (scp)": "sftp", "sftp": "sftp", "ftp": "ftp",
          "0": "scp", "1": "sftp", "2": "sftp", "5": "ftp"}
_PORTS = {"sftp": 22, "scp": 22, "ftp": 21}
_TLS = {0: "none", 1: "implicit", 2: "explicit", 3: "explicit"}
#: The elements that are read. Every other one is named in the closing message.
_TAKEN = frozenset((
    "HostName", "PortNumber", "UserName", "Password", "PublicKeyFile", "FSProtocol", "Ftps",
    "RemoteDirectory", "LocalDirectory", "Compression", "FtpPasvMode", "PingInterval",
    "PingIntervalSecs", "PingIntervalSec", "PingType", "Timeout", "TryAgent"))
_ESCAPED = re.compile(rb"%([0-9A-Fa-f]{2})")

#: A session of the file. ``state``: ``READY`` or why it is not taken. ``values``: the
#: fields of an entry of the session list. ``password``: there is a text of one.
#: ``port``: the port in the file was none, and ``values`` has the one of the kind.
#: ``left``: the elements that nothing was made of, sorted.
Found = collections.namedtuple("Found", "name state values password port left")


class Refused(Exception):
    """The file cannot be read. ``why``: the last word of the key of its text."""

    def __init__(self, why):
        Exception.__init__(self, why)
        self.why = why


class _Tree(xml.etree.ElementTree.TreeBuilder):
    # (never reached: ``_sessions`` has looked for it. The parser would go on to
    # the end of what it was given before this is heard of)
    def doctype(self, name, pubid, system):
        raise Refused("doctype")


def _sessions(data):
    """The ``Session`` elements of a file, which is judged here."""
    if len(data) > MAX_FILE:
        raise Refused("large")
    try:
        said = bytes(data).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refused("encoding") from None
    if "\0" in said:                    # (plain letters in UTF-16 are UTF-8 with these)
        raise Refused("encoding")
    low = said.lower()
    if "<!doctype" in low or "<!entity" in low:
        raise Refused("doctype")
    try:
        parser = xml.etree.ElementTree.XMLParser(target=_Tree(), encoding="utf-8")
        parser.feed(said.encode("utf-8"))
        root = parser.close()
    except (xml.etree.ElementTree.ParseError, LookupError, ValueError):
        raise Refused("broken") from None
    version = re.match(r"([0-9]{1,4})(\.[0-9.]*)?\Z", root.get("version") or "")
    if root.tag != "NetBox" or version is None or int(version.group(1)) < 2:
        raise Refused("other")
    out = root.findall("Sessions/Session")
    if len(out) > MAX_SESSIONS:
        raise Refused("many")
    return out


def _values(session):
    """``{element: text}``; of two with one name the first, as NetBox has it."""
    out = {}
    for one in session:
        if isinstance(one.tag, str):
            out.setdefault(one.tag, one.text or "")
    return out


def _name(session):
    """The name, with ``/`` between the folders: without control characters, blanks at
    an end of a part, and empty parts. "" when nothing of it is left."""
    raw = (session.get("name") or "").encode("utf-8", "replace")
    raw = _ESCAPED.sub(lambda found: bytes((int(found.group(1), 16),)), raw)
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    said = "".join(c for c in raw.decode("utf-8", "replace") if text.shown(c) == c)
    said = "/".join(part.strip() for part in said.split("/") if part.strip())
    # (a cut can leave a blank or a slash at the end)
    return said[:LONGEST].strip("/ ")


def _whole(said, low, high):
    """A whole number of the file, or None: none, or out of range."""
    said = said.strip()
    if not re.match(r"[0-9]{1,9}\Z", said) or not low <= int(said) <= high:
        return None
    return int(said)


def _yes(said, default):
    said = said.strip().lower()
    return default if not said else said in ("yes", "true", "1", "-1")


def _plain(said):
    """Can it be drawn as it is, and is it of a length anything here has?"""
    return text.shown(said) == said and len(said) <= MAX_VALUE


def _one(session, local):
    """The ``Found`` of an element."""
    got = _values(session)
    left = {name for name in got if name not in _TAKEN}

    def value(name):
        return got.get(name, "")

    name, host, user = _name(session), value("HostName"), value("UserName")
    kind = _KINDS.get(value("FSProtocol").strip().lower())
    ftp = kind == "ftp"
    values = {"kind": kind, "host": host, "user": user or None}

    def taken(element, found):
        """``found``, and the element is named when that is None."""
        if found is None and value(element).strip():
            left.add(element)
        return found

    fits = all(_plain(said) for said in (host, user, value("RemoteDirectory"),
                                         value("LocalDirectory")))
    state = UNSUPPORTED if kind is None else READY if fits and host else UNREADABLE
    port = None
    if state == READY:
        port = _whole(value("PortNumber"), 1, 65535)
        values["port"] = _PORTS[kind] if port is None else port
        start = value("RemoteDirectory")
        values["start"] = taken("RemoteDirectory", start if start.startswith("/") else None)
        values["local"] = taken("LocalDirectory",
                                local(value("LocalDirectory")) if value("LocalDirectory") else None)
        key = value("PublicKeyFile")
        values["identity"] = taken("PublicKeyFile",
                                   key if key and _plain(key) and not ftp else None)
        values["timeout"] = taken("Timeout", _whole(value("Timeout"), 1, 86400))
        if ftp:
            said = value("Ftps").strip()
            tls = _TLS.get(_whole(said, 0, 3) if said else 0)
            # (a number nobody knows is no reason to go without protection)
            values["tls"] = taken("Ftps", tls) or "explicit"
            values["passive"] = _yes(value("FtpPasvMode"), True)
        else:
            values["compression"] = _yes(value("Compression"), False)
            values["agent"] = _yes(value("TryAgent"), True)
        if _whole(value("PingType") or "0", 0, 9) != 0:
            seconds = None if ftp else _ping(got)
            if seconds is None:
                left.add("PingInterval")
            values["keep_alive"] = seconds or 0
    name = name or _host_name(host)
    return Found(name, state, values, bool(value("Password").strip()),
                 port is None and bool(value("PortNumber").strip()), sorted(left))


def _ping(got):
    """Seconds between two signs of life, None when they are out of the range that ssh
    is given here (``PingInterval`` is minutes)."""
    minutes = _whole(got.get("PingInterval") or "0", 0, 60)
    seconds = _whole(got.get("PingIntervalSecs") or got.get("PingIntervalSec") or "0", 0, 3600)
    if minutes is None or seconds is None or minutes * 60 + seconds > 3600:
        return None
    # (SessionData.cpp: no interval at all is 30 seconds)
    return minutes * 60 + seconds or 30


def _host_name(host):
    """A name for a session that has none."""
    said = "".join(c for c in host if text.shown(c) == c and c != "/").strip()
    return said[:LONGEST].strip() or "?"


def read(data, local):
    """The sessions of a file, a list of ``Found``, in its order. ``local(text)``: the
    location of a folder of this machine, or None. ``Refused`` for a file that is
    none."""
    return [_one(session, local) for session in _sessions(data)]


def passwords(data, wanted):
    """``(index, scrambled text)`` of the sessions whose index is in ``wanted``. The text
    is for the engine alone (``secret_store.SecretStore.import_netbox``): it is kept
    nowhere and shown nowhere."""
    for index, session in enumerate(_sessions(data)):
        if index in wanted:
            yield index, _values(session).get("Password", "").strip()

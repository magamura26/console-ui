"""What a dialog for the attributes of an entry asks the engine.

    asked = Attributes()                        # the engine of the process
    rows, complete, elsewhere = accounts("user")  # [(0, "root"), ...]
    account_name("group", 100)                  # "users", or None
    own = own_accounts()                        # Own(uid, may_give, groups)
    now = asked.times(at)                       # Times(...), in milliseconds
    flags = asked.flags(at)                     # Flags, or None
    kind, detail = asked.info(at)               # ("rpm", "v3.0 bin ...")

Each of these calls can wait (a disk, a directory service) and belongs on a
worker thread. Nothing here changes an entry: that is the job "attrs"
(``core/jobs.py``), whose options are

``mode``                      all permission bits, at most 0o7777, or
``mode_set``, ``mode_clear``  bits to set and to clear on each entry, and
``mode_x``                    of the bits 0o111, those set only on folders and
                              on files that had one of them before (the ``X``
                              of chmod). Before means: before the job.
                              ``mode_clear`` and ``mode_x`` with 0o111 together
                              so give a file that ran all three bits, where
                              ``chmod a-x,a+X`` would leave it none
``uid``, ``gid``              numbers; one without the other is fine
``mtime_ns``, ``atime_ns``,   nanoseconds since 1970, or "now": one moment
``ctime_ns``                  for the whole job, when it began. ``ctime_ns``
                              is when the entry was made; only Windows sets it,
                              elsewhere it is not looked at
``inode_set``, ``inode_clear``  the flags of ``INODE_FLAGS``
``attrs_set``, ``attrs_clear``  the attribute bits of Windows
``recursive``                 what is in folders too. A folder gets its times
                              when its content is done
``follow``                    for a source that is a link the entry it points
                              to; without it the link itself, whose mode and
                              flags are none and are left out without an error

A field that is not given stays as it is. An entry that refuses has a line in
the log of the job, and the job goes on. ``reason`` of such a line (code
"permission") is one of ``REASONS`` where the engine knows it.

Inode flags that nobody can change on the file system of an entry are one error
"unsupported" for it, with their letters in ``detail``; its other changes are
made. Two lines are notes and no errors: "unsupported" for a file that was to
get a flag only a folder can have, and "setid-cleared" for an entry that has
less of set-user-id and set-group-id in the end than the change asked for:
``detail`` begins with the bits ("6000 (set-user-id, set-group-id)"). The
system takes them from a file with a new owner or group; the job leaves it at
that, unless ``mode`` or ``mode_set`` names them.

``rust/connav-core/src/accounts.rs``, ``inode.rs`` and ``sniff.rs`` have the
rules in full.
"""
import collections

from . import engine as _engine

__all__ = ["REASONS", "Accounts", "Own", "Flags", "Times", "accounts", "account_name", "account_id",
           "own_accounts", "inode_table", "file_kinds", "Attributes"]

#: Why a change of attributes was refused, ``reason`` of the error
#: "permission". "immutable": the entry has the inode flag ``i``.
#: "append-only": it has ``a``. "no-right": ``i``, ``a`` and ``j`` are changed
#: only by who has the right for it.
REASONS = ("immutable", "append-only", "no-right")


class Accounts(collections.namedtuple("Accounts", "rows complete elsewhere")):
    """The users or groups of this system: ``(id, name)`` sorted by name;
    whether these are all; and whether the system is set up to have accounts
    from somewhere else than its files too, a directory service for example,
    which only ``ask=True`` asks."""
    __slots__ = ()


class Own(collections.namedtuple("Own", "uid may_give groups")):
    """Who this process is: its effective user, whether that is the user 0
    (nothing else is looked at), and the numbers of its groups. The owner of
    an entry can give it to each of these groups."""
    __slots__ = ()


class Flags(collections.namedtuple("Flags", "flags known changeable mine sure")):
    """The inode flags of an entry, as bits: those that are set, those its
    file system knows, those a user can change at all, and those this process
    may change on this entry. ``sure`` False: ``known`` and ``changeable`` are
    a guess, because the engine has no table for the file system."""
    __slots__ = ()


class Times(collections.namedtuple("Times", "accessed modified changed made")):
    """Milliseconds since 1970, None where there is none. ``changed``, when
    the status of the entry changed last, cannot be set on any system.
    ``made`` is there on Windows, where it can be set, and None elsewhere."""
    __slots__ = ()


def accounts(kind, *, limit=20000, timeout=5.0, ask=False):
    """``Accounts``: the users (``kind`` "user") or the groups ("group").

    Without ``ask`` those of ``/etc/passwd`` or ``/etc/group``, and nobody
    else is asked; ``complete`` is then "all the files hold". With it, which
    the user has to want, those the system's own lookup gives; that can go to
    a server. ``complete`` False: the limit or the time was over, or the
    reading failed; the rows until then are there. A directory service may
    show none of its accounts here and say that this was all: ``account_id``
    with ``ask`` finds them all the same. ``EngineError`` "unsupported" on
    Windows."""
    return Accounts(*_engine.load().accounts(kind, limit=limit, timeout=timeout, ask=ask))


def account_name(kind, id, *, ask=False, timeout=5.0):
    """The name of the user or group ``id``, or None: it has none. On Windows
    ``id`` is the text of a security identifier (``Attributes.owner``) and
    ``kind`` is not looked at.

    ``EngineError`` "needs-network": this machine does not name it by itself
    (Unix: it is not in the files), and nobody was asked. With ``ask=True``,
    which the user has to want, the system's own lookup answers, and that can
    go to a server. "not-all-read" (Unix, without ``ask``): the file has more
    rows than are read of it, and the account is not among those. "timed-out":
    no answer within ``timeout`` seconds."""
    return _engine.load().account_name(kind, id, ask=ask, timeout=timeout)


def account_id(kind, name, *, ask=False, timeout=5.0):
    """The number of the user or group ``name``, or None: there is none.
    ``ask``, ``timeout`` and the errors are as for ``account_name``.
    "unsupported" on Windows."""
    return _engine.load().account_id(kind, name, ask=ask, timeout=timeout)


def own_accounts():
    """``Own``. "unsupported" on Windows."""
    return Own(*_engine.load().own_accounts())


def inode_table():
    """``((bit, letter, name), ...)`` of every inode flag there is; the letter
    is that of chattr, "" where it has none."""
    return _engine.load().INODE_FLAGS


def file_kinds():
    """Every kind ``Attributes.info`` can answer."""
    return _engine.load().FILE_KINDS


def _ms(ns):
    # (down, also before 1970)
    return None if ns is None else ns // 1000000


class Attributes(object):
    """The questions to one entry. ``follow``: to what a link points to.
    ``away``: pairs of links that may be passed, as everywhere; without them
    the error is "network-link", and nothing behind the link was asked."""

    def __init__(self, engine=None):
        self._engine = _engine.get() if engine is None else engine
        self._core = _engine.load()

    def flags(self, location, *, follow=False, away=None):
        """``Flags``, or None: the entry has none (a link, a device, a file
        system without them, another system than Linux). ``F`` is among the
        changeable ones of a folder also where the file system was not made
        for it: nothing tells before the job tries."""
        found = self._core.inode_flags(self._engine, location, follow=follow, away=away)
        return None if found is None else Flags(*found)

    def owner(self, location, *, follow=False, away=None):
        """Windows: the security identifier of the owner ("S-1-5-..."), read
        from the entry; no name is looked up. None elsewhere."""
        return self._core.owner(self._engine, location, follow=follow, away=away)

    def info(self, location, *, follow=False, away=None, timeout=5.0):
        """``(kind, detail)``: what kind of file it is (one of
        ``file_kinds()``) from its facts and its first bytes, and one line
        the file says of itself, which its maker wrote: at most 200 cells of
        characters that can be seen, "?" for every other one. A file that
        cannot be looked at is "unreadable" with the code of the error, also
        when not even its facts are given."""
        return self._core.file_info(self._engine, location, follow=follow, away=away, timeout=timeout)

    def times(self, location, *, follow=False, away=None):
        """``Times``."""
        row = self._engine.stat(location, follow=follow, away=away)
        mtime, made, atime, changed = row[5], row[6], row[7], row[14]
        # (a system without the attributes of Windows has the change time twice)
        return Times(_ms(atime), _ms(mtime), _ms(changed), None if row[11] is None else _ms(made))

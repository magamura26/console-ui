"""The secret store: saved passwords, encrypted under one master password.

    store = SecretStore()
    store.state()                       # "none", "locked" or "open"
    store.create(master)                # makes the file, and opens
    store.put("site:box", password)     # the one way a value goes in
    store.has("site:box")               # True; needs no key
    store.lock()

The store is the engine's (``rust/connav-core/src/secrets.rs``): it makes the
key from the master password (Argon2id, 64 MiB, about a second), encrypts each
item by itself (ChaCha20-Poly1305, the name bound to it) and keeps them in
``secrets.json`` in ConNAV's state folder, a file for its owner alone that is
replaced in one step. The engine writes that file itself; ``state.py`` makes
and checks the folder and says where the file is.

Nothing here gives a saved value, the key or the master password back: there
is no call for it. A value goes in through ``put``, or as a NetBox file has it
through ``import_netbox``, and is read by the engine's
own session code, inside the engine. What is typed lives in a ``str`` of the
interpreter until that is collected, which nothing here can wipe.

``state()``: "none" (no file), "locked" (a file, and no key in memory; also a
file that is no store: ``unlock`` says what is wrong with it), "open". A store
whose master password is forgotten is ``reset``: the file goes, with every
item; what else knows a name (the list of sessions) stays.

Every call but ``lock`` reads the file, and ``create``, ``unlock`` and
``change`` compute for a second or two: not for the loop thread. All of them
release the interpreter lock. A ``lock`` that comes while another thread is
in one of the three wins: the store is locked afterwards (``unlock`` says
``secrets-locked`` then).

A write that was killed leaves ``secrets.json.connav-part``, a copy of the
store under the master password of that moment. The store removes it at its
next write, at ``change`` and at ``reset``; ``state.py`` removes one that is
an hour old at the first save of a run.

The errors (``EngineError.code``): ``secrets-locked`` (the store is not open;
also after another ConNAV gave the file another master password),
``secrets-wrong`` (the master password does not open it), ``exists``
(``create`` where a file is; a write where the name of the part file is taken
by what is no file of the user's), ``not-found`` (``unlock``, ``change`` or ``put``
where none is), ``corrupt`` and ``unsupported`` (the file is no store, or one
of a later version), ``changed`` (another program wrote the file at the same
moment: nothing was replaced), ``rights-not-kept`` (the file cannot be made
for its owner alone on that file system: nothing was written), ``limit``,
``invalid-argument`` (an empty master password; a name or a value that may not
be one). A name: 1 to 128 printable ASCII characters without ``"`` and ``\\``,
no blank at either end. A value: 1 to 1023 bytes as UTF-8, without NUL,
carriage return and line feed.
"""
from . import engine as _engine
from . import state

__all__ = ["LOCKED", "NAME", "WRONG", "SecretStore"]

#: The state file: ``secrets.json``.
NAME = "secrets"
#: ``EngineError.code``: the store is not open.
LOCKED = "secrets-locked"
#: ``EngineError.code``: the master password does not open the store.
WRONG = "secrets-wrong"


class SecretStore(object):
    """The secret store of one engine (default: the engine of the process).
    ``path``: the file, for a test; by default ``secrets.json`` in the state
    folder, which is made and checked (``state.StateError``)."""

    def __init__(self, engine=None, path=None):
        self.core = _engine.load()
        self.engine = engine if engine is not None else _engine.get()
        self.core.secrets_file(self.engine, path if path is not None else state.path(NAME))

    def state(self):
        """"none", "locked" or "open" (see the module text)."""
        return self.core.secrets_state(self.engine)

    def create(self, master):
        """Make the file, with no item, and open the store."""
        self.core.secrets_create(self.engine, master)

    def unlock(self, master):
        """Open the store. ``secrets-wrong``: it is as it was."""
        self.core.secrets_unlock(self.engine, master)

    def lock(self):
        """Wipe the key. The file stays."""
        self.core.secrets_lock(self.engine)

    def change(self, old, new):
        """Another master password: every item is encrypted again, and the
        file replaced when all of them are. The store is open afterwards; on
        an error the file is as it was."""
        self.core.secrets_change(self.engine, old, new)

    def put(self, name, value):
        """Save the text ``value`` under ``name``, over what was there. The
        store is open."""
        self.core.secrets_put(self.engine, name, value)

    def import_netbox(self, kind, scrambled, user, host, port):
        """Read the password ``scrambled`` of a NetBox session file back, inside
        the engine, and save it for the account of a session of ``kind`` ("sftp",
        "scp", "ftp"). The store is open. "stored", or why not: "no fit", "master
        password", "empty", "unreadable"."""
        return self.core.secrets_import_netbox(self.engine, kind, scrambled, user, host, port)

    def has(self, name):
        """Is there an item ``name``? Needs no key."""
        return self.core.secrets_has(self.engine, name)

    def drop(self, name):
        """Take the item out; False when there was none. Needs no key."""
        return self.core.secrets_drop(self.engine, name)

    def reset(self):
        """Delete the file, with every item, and wipe the key."""
        self.core.secrets_reset(self.engine)

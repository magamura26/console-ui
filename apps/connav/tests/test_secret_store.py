"""Tests of the secret store through the binding and ``core/secret_store.py``.

The store itself is tested in the engine (``rust/connav-core/src/secrets/
tests.rs``), with small parameters that nothing here can reach. These tests
run the real ones (Argon2id with 64 MiB), so there are few of them. Every
password is a word made up for the test."""
import os
import unittest

import connav_support as support
from connav_support import Tree, core

from apps.connav.core import secret_store, state  # noqa: E402

MASTER = "walnut-harbour-master"
OTHER = "pebble-lantern-master"
CALLS = ["secrets_change", "secrets_create", "secrets_drop", "secrets_file", "secrets_has",
         "secrets_import_netbox", "secrets_lock", "secrets_put", "secrets_reset",
         "secrets_state", "secrets_unlock"]


class Secrets(Tree):
    def setUp(self):
        Tree.setUp(self)
        # an engine of its own: the store of the process is nobody's to open
        self.engine = core.Engine()
        self.file_path = self.path("secrets.json")
        self.store = secret_store.SecretStore(self.engine, self.file_path)

    def code(self, call, *args):
        with self.assertRaises(core.EngineError) as e:
            call(*args)
        return e.exception.code

    def raw(self):
        with open(self.file_path, "rb") as f:
            return f.read()

    def test_the_calls(self):
        store = self.store
        self.assertEqual(store.state(), "none")
        self.assertFalse(store.has("site:box"))
        self.assertEqual(self.code(store.unlock, MASTER), "not-found")
        self.assertIsNone(store.create(MASTER))
        self.assertEqual(store.state(), "open")
        self.assertEqual(self.code(store.create, MASTER), "exists")
        self.assertIsNone(store.put("site:box", "copper kettle 7"))
        self.assertIsNone(store.put("site:other", "p\u00e4ss \U0001f511"))
        self.assertIs(store.has("site:box"), True)
        self.assertIs(store.has("site:none"), False)
        self.assertEqual(os.listdir(self.dir), ["secrets.json"])
        # what is in the file: the names, the parameters, and no clear value
        raw = self.raw()
        self.assertTrue(raw.startswith(b'{\n "version": 1,\n "kdf": "argon2id",\n "memory_kib": 65536,'
                                       b'\n "passes": 3,\n "lanes": 1,\n "salt": "'), raw[:120])
        self.assertIn(b'"site:box": "', raw)
        for clear in ("copper kettle 7", "p\u00e4ss \U0001f511", MASTER):
            data = clear.encode("utf-8")
            self.assertNotIn(data, raw)
            self.assertNotIn(data.hex().encode("ascii"), raw)
        # locked: the names are still known, nothing is saved
        self.assertIsNone(store.lock())
        self.assertEqual(store.state(), "locked")
        self.assertIs(store.has("site:box"), True)
        self.assertEqual(self.code(store.put, "site:box", "x"), secret_store.LOCKED)
        self.assertEqual(self.code(store.unlock, OTHER), secret_store.WRONG)
        self.assertEqual(store.state(), "locked")
        self.assertEqual(self.raw(), raw)
        self.assertIsNone(store.unlock(MASTER))
        self.assertEqual(store.state(), "open")
        # another engine reads the same file, and is locked until it is opened
        other = secret_store.SecretStore(core.Engine(), self.file_path)
        self.assertEqual(other.state(), "locked")
        self.assertIs(other.drop("site:other"), True)
        self.assertIs(other.drop("site:other"), False)
        self.assertIs(store.has("site:other"), False)
        # another master password
        self.assertEqual(self.code(store.change, OTHER, "x"), secret_store.WRONG)
        self.assertIsNone(store.change(MASTER, OTHER))
        self.assertEqual(store.state(), "open")
        self.assertEqual(self.code(other.unlock, MASTER), secret_store.WRONG)
        self.assertIsNone(other.unlock(OTHER))
        self.assertIs(other.has("site:box"), True)
        # reset: the file goes, for every engine
        self.assertIsNone(store.reset())
        self.assertEqual((store.state(), other.state()), ("none", "none"))
        self.assertEqual(os.listdir(self.dir), [])

    def test_no_call_gives_a_value(self):
        # the calls of the binding are these eleven, and none of them reads a
        # value, a key or a master password; nor is there a way to the small
        # parameters of the engine's own tests
        self.assertEqual(sorted(n for n in dir(core) if "secret" in n.lower()), CALLS)
        self.assertEqual([n for n in dir(self.engine) if "secret" in n.lower()], [])
        self.assertEqual(sorted(n for n in dir(self.store) if not n.startswith("_")),
                         ["change", "core", "create", "drop", "engine", "has", "import_netbox", "lock",
                          "put", "reset", "state", "unlock"])
        self.store.create(MASTER)
        self.store.put("site:box", "copper kettle 7")
        # what the calls answer: nothing, a state, yes or no, how an import went
        # ("ab" for "me" at "192.0.2.7", worked out in the engine's netbox.rs)
        scrambled = "A35C515E11F031396D656E726C726E726B3D3E77"
        self.assertEqual([self.store.import_netbox("sftp", scrambled, user, "192.0.2.7", None)
                          for user in ("me", "you")], ["stored", "no fit"])
        answers = [self.store.put("site:box", "violet-anchor"), self.store.unlock(MASTER),
                   self.store.change(MASTER, OTHER), self.store.lock(), self.store.state(),
                   self.store.has("site:box"), self.store.drop("site:box"), self.store.reset()]
        self.assertEqual(answers, [None, None, None, None, "locked", True, True, None])

    def test_what_is_no_master_password_no_name_and_no_value(self):
        store = self.store
        half = "walnut\udc80harbour"
        for bad in ("", b"walnut", None, 7, half, "m" * 1025):
            self.assertEqual(self.code(store.create, bad), "invalid-argument", repr(bad))
        self.assertEqual(os.listdir(self.dir), [])
        store.create(MASTER)
        raw = self.raw()
        for bad in ("", None, half):
            self.assertEqual(self.code(store.unlock, bad), "invalid-argument", repr(bad))
            self.assertEqual(self.code(store.change, MASTER, bad), "invalid-argument", repr(bad))
            self.assertEqual(self.code(store.change, bad, MASTER), "invalid-argument", repr(bad))
        for name in ("", " a", "a\"b", "a\\b", "n\u00e4me", "n" * 129, None, b"a", half):
            self.assertEqual(self.code(store.put, name, "x"), "invalid-argument", repr(name))
            self.assertEqual(self.code(store.has, name), "invalid-argument", repr(name))
            self.assertEqual(self.code(store.drop, name), "invalid-argument", repr(name))
        for value in ("", "a\nb", "a\rb", "a\0b", "v" * 1024, None, b"x", half):
            self.assertEqual(self.code(store.put, "site:box", value), "invalid-argument", repr(value))
        self.assertEqual(self.raw(), raw)
        # no error holds what was typed
        for call, args in ((store.unlock, (OTHER,)), (store.change, (OTHER, "violet-anchor")),
                           (store.put, ("site:box", "copper\nkettle")), (store.put, (" bad", "amber-thimble")),
                           (store.create, (half,)), (store.put, ("site:box", "amber\udc80thimble"))):
            with self.assertRaises(core.EngineError) as e:
                call(*args)
            said = "%s %r %s %s" % (e.exception, e.exception, e.exception.detail, e.exception.args)
            for word in (OTHER, "violet-anchor", "kettle", "thimble", "harbour"):
                self.assertNotIn(word, said)
            self.assertIsNone(e.exception.__cause__)
            self.assertIsNone(e.exception.__context__)

    def test_the_file_is_in_the_state_folder(self):
        with support.mock.patch.dict(os.environ, {"CONUI_CONFIG": self.path("conui", "config.json")}):
            state._swept.clear()
            store = secret_store.SecretStore(core.Engine())
            self.assertEqual(store.state(), "none")
            store.create(MASTER)
            self.assertEqual(store.state(), "open")
            home = self.path("conui", "connav")
            self.assertEqual(state.path(secret_store.NAME), os.path.join(home, "secrets.json"))
            self.assertEqual(os.listdir(home), ["secrets.json"])
            if not support.WINDOWS:
                self.assertEqual(os.stat(os.path.join(home, "secrets.json")).st_mode & 0o7777, 0o600)
            # the file is the engine's: the reader of the other state files
            # takes it for what it is, a JSON file, and that is all it is to it
            self.assertEqual(state.load(secret_store.NAME)["version"], 1)


if __name__ == "__main__":
    unittest.main()

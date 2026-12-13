"""X7.5, the pure parts (every platform): trigger definitions and their file."""
import json
import os
import shutil
import tempfile
import unittest

from conmux import monitors

POSIX = os.name == "posix"


def good_trigger(**kw):
    t = {"name": "errs", "match": "ERROR|FATAL", "actions": [{"toast": "bad: {line}"}, {"bell": True}]}
    t.update(kw)
    return t


class Triggers(unittest.TestCase):
    def parse(self, *ts):
        return monitors.parse_triggers({"version": 1, "triggers": list(ts)})

    def bad(self, needle, *ts, **top):
        data = {"version": 1, "triggers": list(ts)}
        data.update(top)
        with self.assertRaises(monitors.TriggerError) as cm:
            monitors.parse_triggers(data)
        self.assertIn(needle, str(cm.exception))

    def test_good(self):
        t, = self.parse(good_trigger(ignore_case=True, session="work", min_interval=0.5,
                                     actions=[{"toast": "x", "level": "error"},
                                              {"bookmark": "mark {line}"},
                                              {"command": ["notify-send", "conmux"]}]))
        self.assertEqual((t.name, t.session, t.interval, t.source), ("errs", "work", 0.5, "config"))
        self.assertTrue(t.rx.search("an error"))
        self.assertEqual([a[0] for a in t.actions], ["toast", "bookmark", "command"])
        self.assertEqual(t.actions[0][2], 2)
        self.assertEqual(t.actions[2][1], ["notify-send", "conmux"])

    def test_messages_name_the_key(self):
        self.bad("triggers[0]: unknown key 'cmd'", good_trigger(cmd=1))
        self.bad("match", good_trigger(match=""))
        self.bad("match: not a valid regular expression", good_trigger(match="("))
        self.bad("min_interval", good_trigger(min_interval=0))
        self.bad("min_interval", good_trigger(min_interval=True))
        self.bad("actions", good_trigger(actions=[]))
        self.bad("exactly one of", good_trigger(actions=[{"toast": "a", "bell": True}]))
        self.bad("exactly one of", good_trigger(actions=[{"x": 1}]))
        self.bad("unknown key 'level' for bell", good_trigger(actions=[{"bell": True, "level": "info"}]))
        self.bad("actions[0].level", good_trigger(actions=[{"toast": "a", "level": "loud"}]))
        self.bad("command", good_trigger(actions=[{"command": "rm -rf /"}]))      # a string: no shell
        self.bad("command", good_trigger(actions=[{"command": []}]))
        self.bad("command", good_trigger(actions=[{"command": ["ok", 3]}]))
        self.bad("bell", good_trigger(actions=[{"bell": False}]))
        self.bad("used twice", good_trigger(), good_trigger())
        self.bad("session", good_trigger(session="a/b"))
        with self.assertRaises(monitors.TriggerError):
            monitors.parse_triggers({"version": 2, "triggers": []})
        with self.assertRaises(monitors.TriggerError):
            monitors.parse_triggers([])
        with self.assertRaises(monitors.TriggerError):
            monitors.parse_triggers({"version": 1, "triggers": [], "extra": 1})
        with self.assertRaises(monitors.TriggerError):
            self.parse(*[good_trigger(name="n%d" % i) for i in range(monitors.MAX_TRIGGERS + 1)])

    def test_messages_name_the_key_about_a_command_string(self):
        with self.assertRaises(monitors.TriggerError) as cm:
            self.parse(good_trigger(actions=[{"command": "rm -rf /"}]))
        self.assertIn("no shell is run", str(cm.exception))

    def test_default_names_are_unique(self):
        ts = self.parse({"match": "a", "actions": [{"bell": True}]},
                        {"match": "b", "actions": [{"bell": True}]})
        self.assertEqual(len(set(t.name for t in ts)), 2)


@unittest.skipUnless(POSIX, "modes")
class TriggerFile(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmxt", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = os.path.join(self.root, "triggers.json")

    def put(self, obj, mode=0o600, raw=None):
        with open(self.path, "w") as f:
            f.write(raw if raw is not None else json.dumps(obj))
        os.chmod(self.path, mode)

    def test_missing_is_no_triggers(self):
        self.assertEqual(monitors.load_config(self.path), [])
        self.assertEqual(monitors.load_config(os.path.join(self.root, "no", "t.json")), [])

    def test_loads(self):
        self.put({"version": 1, "triggers": [good_trigger()]})
        self.assertEqual([t.name for t in monitors.load_config(self.path)], ["errs"])

    def test_refused_when_others_can_write(self):
        for mode in (0o666, 0o662, 0o622):
            self.put({"version": 1, "triggers": []}, mode)
            with self.assertRaises(monitors.TriggerError) as cm:
                monitors.load_config(self.path)
            self.assertIn("writable by others", str(cm.exception))
        self.put({"version": 1, "triggers": []}, 0o644)
        monitors.load_config(self.path)
        os.chmod(self.root, 0o777)
        try:
            with self.assertRaises(monitors.TriggerError) as cm:
                monitors.load_config(self.path)
            self.assertIn("directory", str(cm.exception))
        finally:
            os.chmod(self.root, 0o700)

    def test_not_valid(self):
        for raw in ("{", "[]", json.dumps({"version": 1, "triggers": [{"match": "("}]})):
            self.put(None, raw=raw)
            with self.assertRaises(monitors.TriggerError):
                monitors.load_config(self.path)
        os.unlink(self.path)
        os.mkfifo(self.path)
        with self.assertRaises(monitors.TriggerError):
            monitors.load_config(self.path)


if __name__ == "__main__":
    unittest.main()

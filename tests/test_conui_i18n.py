"""
Tests for console_ui.i18n: the string-table runtime, the shipped tables, and
the places in the library that read them. Headless; same termios stub as the
other TUI tests.
"""
import datetime
import json
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402

LIB = os.path.join(REPO, "console_ui", "i18n")


def _tables():
    out = {}
    for f in sorted(os.listdir(LIB)):
        if f.endswith(".json"):
            with open(os.path.join(LIB, f), encoding="utf-8") as fh:
                out[f[:-5]] = json.load(fh)
    return out


def _placeholders(s):
    return sorted(re.findall(r"\{(\w+)\}", str(s)))


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        for k in ("CONUI_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
            os.environ.pop(k, None)

    def tearDown(self):
        self._env.stop()
        i18n.reset()


class RuntimeTests(_Base):
    def test_lazy_load_on_first_t(self):
        # No load(), no App(): the English value comes back, not the key.
        self.assertEqual(i18n.t("dialog.ok"), "OK")
        self.assertEqual(i18n.lang, "en")

    def test_missing_key_returns_key_and_warns_once(self):
        with self.assertLogs("console_ui.i18n", level="WARNING") as cm:
            self.assertEqual(i18n.t("nope.key"), "nope.key")
            self.assertEqual(i18n.t("nope.key"), "nope.key")
        self.assertEqual(len(cm.output), 1)

    def test_placeholders_filled(self):
        self.assertEqual(i18n.t("cmd.hint", n=3, total=9),
                         "3/9   Enter: run   Esc: close")

    def test_unknown_placeholder_left_intact(self):
        i18n.load("en")
        i18n._tables["en"]["x.y"] = "a {gone} b"
        self.assertEqual(i18n.t("x.y"), "a {gone} b")
        self.assertEqual(i18n.t("x.y", other=1), "a {gone} b")

    def test_placeholder_attribute_and_index_access_stay_literal(self):
        i18n.load("en")
        i18n._tables["en"].update({"x.attr": "a {n.__class__} b", "x.idx": "{n[0]}!",
                                   "x.conv": "{n.real!r:>4}|{n:>3}"})
        self.assertEqual(i18n.t("x.attr", n=3), "a {n.__class__} b")
        self.assertEqual(i18n.t("x.idx", n="abc"), "{n[0]}!")
        self.assertEqual(i18n.t("x.conv", n=7), "{n.real!r:>4}|  7")

    def test_malformed_template_returned_unchanged(self):
        i18n.load("en")
        i18n._tables["en"].update({"x.open": "{n", "x.close": "a } b", "x.pos": "{} {0}"})
        self.assertEqual(i18n.t("x.open", n=1), "{n")
        self.assertEqual(i18n.t("x.close", n=1), "a } b")
        self.assertEqual(i18n.t("x.pos", n=1), "{} {0}")
        self.assertEqual(i18n.plural("x.open", 2), "{n")

    def test_logger_has_null_handler(self):
        import logging
        i18n._logger()          # the logger is created on the first message
        self.assertTrue(any(isinstance(h, logging.NullHandler)
                            for h in logging.getLogger("console_ui.i18n").handlers))

    def test_all_does_not_shadow_builtins(self):
        self.assertNotIn("set", i18n.__all__)
        self.assertNotIn("list", i18n.__all__)
        self.assertTrue(callable(i18n.set) and callable(i18n.list))
        self.assertIn("off_change", i18n.__all__)
        self.assertIn("ensure_loaded", i18n.__all__)

    def test_plural(self):
        i18n.load("en")
        i18n._tables["en"].update({"h.one": "{n} host", "h.other": "{n} hosts", "k": "flat {n}"})
        self.assertEqual(i18n.plural("h", 1), "1 host")
        self.assertEqual(i18n.plural("h", 0), "0 hosts")
        self.assertEqual(i18n.plural("h", 5), "5 hosts")
        self.assertEqual(i18n.plural("k", 2), "flat 2")

    def test_list_splits_on_bar(self):
        self.assertEqual(len(i18n.list("cal.weekday.short")), 7)
        self.assertEqual(i18n.list("cal.weekday.short")[0], "Mo")

    def test_set_unknown_raises_and_change_fires(self):
        seen = []
        i18n.on_change(seen.append)
        with self.assertRaises(ValueError):
            i18n.set("xx")
        i18n.set("en")
        self.assertEqual(seen, ["en"])

    def test_detect_precedence(self):
        with tempfile.TemporaryDirectory() as d:
            for code, name in (("hu", "Magyar"), ("de", "Deutsch")):
                with open(os.path.join(d, code + ".json"), "w", encoding="utf-8") as fh:
                    json.dump({"_meta": {"language": name, "code": code,
                                         "locale": code, "direction": "ltr"}}, fh)
            i18n.add_dir(d)
            os.environ["LANG"] = "de_DE.UTF-8"
            # Default (None) honours CONUI_LANG only; the OS locale needs "auto".
            self.assertEqual(i18n.load(), "en")
            self.assertEqual(i18n.detect(), "en")
            self.assertEqual(i18n.load("auto"), "de")
            self.assertEqual(i18n.detect(auto=True), "de")
            os.environ["CONUI_LANG"] = "hu"
            self.assertEqual(i18n.load(), "hu")
            self.assertEqual(i18n.load("auto"), "hu")
            self.assertEqual(i18n.load("en"), "en")

    def test_detect_unknown_env_falls_back_to_en(self):
        os.environ["CONUI_LANG"] = "xx"
        self.assertEqual(i18n.load(), "en")
        self.assertEqual(i18n.t("dialog.ok"), "OK")

    def test_explicit_unknown_code_warns_and_falls_back(self):
        with self.assertLogs("console_ui.i18n", level="WARNING") as cm:
            self.assertEqual(i18n.load("xx"), "en")
        self.assertIn("no table for 'xx', using en", cm.output[0])
        self.assertEqual(i18n.lang, "en")

    def test_add_dir_merges_app_over_library_and_falls_back_to_en(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "en.json"), "w", encoding="utf-8") as fh:
                json.dump({"_meta": {"language": "English", "code": "en",
                                     "locale": "en-GB", "direction": "ltr"},
                           "dialog.ok": "Okay", "app.only": "mine"}, fh)
            with open(os.path.join(d, "xx.json"), "w", encoding="utf-8") as fh:
                json.dump({"_meta": {"language": "Xx", "code": "xx",
                                     "locale": "xx", "direction": "ltr"},
                           "app.only": "xx-mine"}, fh)
            i18n.add_dir(d)
            i18n.load("en")
            self.assertEqual(i18n.t("dialog.ok"), "Okay")     # app overrides library
            self.assertEqual(i18n.t("app.only"), "mine")
            i18n.set("xx")
            self.assertEqual(i18n.t("app.only"), "xx-mine")
            self.assertEqual(i18n.t("dialog.cancel"), "Cancel")  # library en fallback
            self.assertIn(("xx", "Xx"), i18n.available())
            self.assertEqual(i18n.available()[0][0], "en")

    def test_reset_drops_app_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "xx.json"), "w", encoding="utf-8") as fh:
                json.dump({"_meta": {"language": "Xx", "code": "xx",
                                     "locale": "xx", "direction": "ltr"}}, fh)
            i18n.add_dir(d)
            i18n.load()
            self.assertTrue(i18n.has("dialog.ok", "en"))
            self.assertIn("xx", [c for c, _ in i18n.available()])
            i18n.reset()
            self.assertNotIn("xx", [c for c, _ in i18n.available()])

    def test_resolve(self):
        self.assertEqual(i18n.resolve("@dialog.ok"), "OK")
        self.assertEqual(i18n.resolve("@@home"), "@home")
        self.assertEqual(i18n.resolve("plain"), "plain")
        self.assertEqual(i18n.resolve(7), 7)
        self.assertIsNone(i18n.resolve(None))

    def test_fmt_helpers(self):
        d = datetime.date(2026, 9, 28)
        t = datetime.time(7, 5, 9)
        self.assertEqual(i18n.fmt_date(d), "2026-09-28")
        self.assertEqual(i18n.fmt_time(t), "07:05")
        self.assertEqual(i18n.fmt_time(t, seconds=True), "07:05:09")
        self.assertEqual(i18n.fmt_datetime(datetime.datetime(2026, 9, 28, 7, 5)),
                         "2026-09-28 07:05")
        self.assertEqual(i18n.fmt_number(1234567.891, digits=2), "1,234,567.89")
        self.assertEqual(i18n.fmt_number(1234), "1,234")
        self.assertEqual(i18n.fmt_bytes(0), "0 B")
        self.assertEqual(i18n.fmt_bytes(1536), "1.5 KB")
        self.assertEqual(i18n.fmt_bytes(3 * 1024 ** 3), "3.0 GB")

    def test_fmt_size_at_the_borders(self):
        kib = 1024
        for n, want in ((0, "0 B"), (1023, "1023 B"), (1024, "1.00 KiB"),
                        (int(9.99 * kib), "9.99 KiB"), (int(9.996 * kib), "10.0 KiB"),
                        (10 * kib, "10.0 KiB"), (int(99.9 * kib) + 1, "99.9 KiB"),
                        (int(99.96 * kib), "100 KiB"), (100 * kib, "100 KiB"),
                        (1023 * kib, "1023 KiB"), (kib * kib - 1, "1.00 MiB"),
                        (kib * kib, "1.00 MiB"), (1556925644, "1.45 GiB"),
                        (2 ** 60, "1.00 EiB")):
            self.assertEqual(i18n.fmt_size(n), want, n)
            self.assertLessEqual(len(i18n.fmt_size(n)), 8)
        for n, want in ((999, "999 B"), (1000, "1.00 KB"), (999499, "999 KB"),
                        (999500, "1.00 MB"), (13002342, "13.0 MB"), (2 ** 60, "1.15 EB")):
            self.assertEqual(i18n.fmt_size(n, "auto_decimal"), want, n)

    def test_fmt_size_exact_and_in_a_width(self):
        size = i18n.fmt_size
        self.assertEqual(size(1048576, "exact_bytes"), "1,048,576")
        self.assertEqual(size(1048576, "exact_bytes", unit=True), "1,048,576 B")
        self.assertEqual(size(2 ** 60, "exact_bytes"), "1,152,921,504,606,846,976")
        for mode in ("exact_bytes", "dynamic"):
            self.assertEqual(size(1048576, mode, 9), "1,048,576")
            self.assertEqual(size(1048576, mode, 8), "1.00 MiB")
        self.assertEqual(size(1048576, "dynamic"), "1.00 MiB")
        self.assertEqual(size(int(9.99 * 1024), "auto_binary", 7), "10 KiB")
        self.assertEqual(size(1023 * 1024, "auto_binary", 7), "1.0 MiB")
        with self.assertRaises(ValueError):
            size(1, "other")

    def test_fmt_size_both(self):
        self.assertEqual(i18n.fmt_size_both(1556925644), "1.45 GiB (1,556,925,644 B)")
        self.assertEqual(i18n.fmt_size_both(1556925644, "auto_decimal"),
                         "1.56 GB (1,556,925,644 B)")
        self.assertEqual((i18n.fmt_size_both(0), i18n.fmt_size_both(1023)), ("0 B", "1,023 B"))

    def test_fmt_size_follows_the_language(self):
        i18n.load("de")
        self.assertEqual(i18n.fmt_size_both(1556925644), "1,45 GiB (1.556.925.644 B)")
        i18n.load("fr")
        self.assertEqual(i18n.fmt_size(1536), "1,50 Kio")

    def test_fmt_number_uses_meta_separators(self):
        i18n.load("en")
        i18n._tables["en"]["_meta"].update({"decimal": ",", "group": " "})
        self.assertEqual(i18n.fmt_number(1234567.5, digits=1), "1 234 567,5")


class TableTests(unittest.TestCase):
    """Every shipped table against en.json (same rules as the Bucket River
    viz/tests/test_i18n.mjs)."""

    @classmethod
    def setUpClass(cls):
        cls.tables = _tables()
        cls.en = cls.tables["en"]
        cls.en_keys = sorted(k for k in cls.en if k != "_meta")

    def test_en_exists_and_is_big_enough(self):
        self.assertIn("en", self.tables)
        self.assertGreater(len(self.en_keys), 40)

    def test_meta_valid(self):
        for code, tb in self.tables.items():
            m = tb.get("_meta")
            self.assertIsInstance(m, dict, code)
            self.assertEqual(m.get("code"), code, code)
            self.assertTrue(isinstance(m.get("language"), str) and len(m["language"]) > 1, code)
            self.assertRegex(m.get("locale", ""), r"^[a-z]{2,3}(-[A-Za-z0-9]+)*$", code)
            self.assertIn(m.get("direction"), ("ltr", "rtl"), code)
            self.assertEqual(len(m.get("decimal", "")), 1, code)
            self.assertEqual(len(m.get("group", "")), 1, code)

    def test_key_parity_and_placeholders(self):
        for code, tb in self.tables.items():
            keys = sorted(k for k in tb if k != "_meta")
            self.assertEqual([k for k in self.en_keys if k not in keys], [], "%s: missing" % code)
            self.assertEqual([k for k in keys if k not in self.en_keys], [], "%s: extra" % code)
            for k in keys:
                self.assertIsInstance(tb[k], str, "%s: %s" % (code, k))
                if self.en[k].strip():
                    self.assertTrue(tb[k].strip(), "%s: %s empty" % (code, k))
                self.assertEqual(_placeholders(tb[k]), _placeholders(self.en[k]),
                                 "%s: %s placeholders" % (code, k))
        for k in self.en_keys:
            if k.endswith(".one"):
                self.assertIn(k[:-4] + ".other", self.en_keys, k)

    def test_lists_have_expected_lengths(self):
        for code, tb in self.tables.items():
            self.assertEqual(len(tb["cal.weekday.short"].split("|")), 7, code)
            self.assertEqual(len(tb["cal.month.long"].split("|")), 12, code)
            self.assertEqual(len(tb["units.bytes"].split("|")), 5, code)

    def test_fmt_patterns_are_valid_strftime(self):
        probe = datetime.datetime(2026, 9, 28, 7, 5, 9)
        for code, tb in self.tables.items():
            for k in ("fmt.date", "fmt.datetime", "fmt.time", "fmt.time.seconds"):
                out = probe.strftime(tb[k])
                self.assertTrue(out and "%" not in out, "%s: %s -> %r" % (code, k, out))
                # month/weekday names would bypass the table: forbid the locale directives
                self.assertNotRegex(tb[k], r"%[aAbBpc]", "%s: %s uses a locale directive" % (code, k))

    def test_every_hint_key_exists_in_en(self):
        import console_ui.widgets_data  # noqa: F401  (each registers HINTS entries)
        import console_ui.widgets_ext  # noqa: F401
        import console_ui.widgets_input  # noqa: F401
        import console_ui.widgets_layout  # noqa: F401
        from console_ui.app import HINTS
        from console_ui.widgets import REGISTRY
        hints = dict(HINTS)
        hints.update({k: c.hint for k, c in REGISTRY.items() if c.hint})
        missing = sorted("%s -> %s" % (kind, key) for kind, key in hints.items()
                         if key and key not in self.en)
        self.assertEqual(missing, [])
        self.assertGreater(len([k for k in hints.values() if k]), 10)

    def test_dialog_hotkeys_unique_within_group(self):
        # A '&' marker is optional; when present, no two buttons of a group share a letter.
        from console_ui.widgets import parse_hotkey
        for code, tb in self.tables.items():
            for group in (("dialog.yes", "dialog.no"), ("dialog.ok", "dialog.cancel")):
                hks = [parse_hotkey(tb[k])[2] for k in group]
                hks = [h.lower() for h in hks if h]
                self.assertEqual(len(hks), len(set(hks)), "%s: %s" % (code, group))


from console_ui import keyboard  # noqa: E402
from console_ui import app as app_mod  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402


def _drive(app, keys, fn):
    frames, pending = [], list(keys)
    orig_repaint, orig_pump = app.repaint, keyboard.pump_input
    app.repaint = lambda: frames.append(app.overlay)
    keyboard.pump_input = lambda *a, **k: [pending.pop(0) if pending else "ESCAPE"]
    try:
        res = fn()
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    return res, frames


def _body(app, draw):
    """Paint one captured overlay callable and return the frame as text
    (same Screen.ch / Screen._i access as tests/test_conui_dialogs.py::_row)."""
    scr = Screen(app.cols, app.rows)
    scr.clear()
    draw(scr)
    return "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                     for y in range(scr.rows))


def _hu_table(d):
    with open(os.path.join(d, "hu.json"), "w", encoding="utf-8") as fh:
        json.dump({"_meta": {"language": "Magyar", "code": "hu", "locale": "hu-HU",
                             "direction": "ltr", "decimal": ",", "group": " "},
                   "dialog.yes": "Igen", "dialog.no": "Nem", "dialog.ok": "Rendben",
                   "app.title": "Konzol", "hint.button": "Enter: aktivál",
                   "cal.month.long": "január|február|március|április|május|június|július|augusztus|szeptember|október|november|december",
                   "cal.weekday.short": "H|K|Sze|Cs|P|Szo|V"}, fh)


class LibraryTests(_Base):
    """The library reads the table: defaults in en are unchanged, hu shows up."""

    def test_default_app_is_english_as_before(self):
        app = App(cols=100, rows=34)
        self.assertEqual(app.title, "Console UI")
        self.assertEqual(app.lang, "en")
        self.assertEqual(app_mod.HINTS["button"], "hint.button")
        from console_ui.widgets import Button
        self.assertEqual(App._status_hint(Button(0, 0, "x"))[0], "Enter/Space: activate")

    def test_hu_confirm_buttons(self):
        with tempfile.TemporaryDirectory() as d:
            _hu_table(d)
            i18n.add_dir(d)
            app = App(cols=100, rows=34, lang="hu")
            self.assertEqual(app.title, "Konzol")
            _, frames = _drive(app, ["ESCAPE"], lambda: app.confirm("T", "line"))
            body = _body(app, frames[0])
            self.assertIn("Igen", body)
            self.assertIn("Nem", body)
            self.assertNotIn("Yes", body)

    def test_explicit_buttons_win_over_table(self):
        with tempfile.TemporaryDirectory() as d:
            _hu_table(d)
            i18n.add_dir(d)
            app = App(cols=100, rows=34, lang="hu")
            _, frames = _drive(app, ["ESCAPE"],
                               lambda: app.confirm("T", "line", yes="Sure", no="Nope"))
            body = _body(app, frames[0])
            self.assertIn("Sure", body)
            self.assertNotIn("Igen", body)

    def test_app_without_lang_keeps_language_chosen_earlier(self):
        i18n.set("hu")
        app = App(cols=100, rows=34)
        self.assertEqual(i18n.lang, "hu")
        self.assertEqual(app.lang, "hu")
        self.assertEqual(i18n.ensure_loaded(), "hu")

    def test_explicit_lang_still_wins_over_earlier_choice(self):
        i18n.set("hu")
        App(cols=100, rows=34, lang="en")
        self.assertEqual(i18n.lang, "en")

    def test_dead_app_listener_is_dropped(self):
        import gc

        def live():
            return len([r for r in i18n._listeners if r() is not None])

        i18n.ensure_loaded()
        before = live()
        app = App(cols=100, rows=34)
        self.assertEqual(live(), before + 1)
        del app
        gc.collect()
        i18n.set("en")                       # must not raise on the dead ref
        self.assertEqual(live(), before)
        self.assertEqual(len(i18n._listeners), before)   # pruned while firing

    def test_off_change_removes_listener(self):
        seen = []
        i18n.on_change(seen.append)
        i18n.off_change(seen.append)
        i18n.set("en")
        self.assertEqual(seen, [])
        app = App(cols=100, rows=34)
        i18n.off_change(app._on_lang_change)
        app.screen._prev = object()
        i18n.set("en")
        self.assertIsNotNone(app.screen._prev)

    def test_set_lang_forces_full_repaint(self):
        with tempfile.TemporaryDirectory() as d:
            _hu_table(d)
            i18n.add_dir(d)
            app = App(cols=100, rows=34)
            app.screen._prev = object()
            app.set_lang("hu")
            self.assertIsNone(app.screen._prev)
            self.assertEqual(app.lang, "hu")
            from console_ui.widgets import Button
            self.assertEqual(App._status_hint(Button(0, 0, "x"))[0], "Enter: aktivál")

    def test_calendar_uses_table_names(self):
        with tempfile.TemporaryDirectory() as d:
            _hu_table(d)
            i18n.add_dir(d)
            app = App(cols=100, rows=34, lang="hu")
            _, frames = _drive(app, ["ESCAPE"],
                               lambda: app.popup_calendar(2, 2, datetime.date(2026, 9, 28)))
            body = _body(app, frames[0])
            self.assertIn("szeptember 2026", body)
            self.assertIn("Sze", body)

    def test_status_keys_follow_table_unless_overridden(self):
        app = App(cols=100, rows=34, lang="en")
        app.chrome = "two-row"
        self.assertIsNone(App.STATUS_KEYS)
        self.assertIn("Tab:move  ↑↓←→:adjust  Enter:do  F10:menu  Ctrl+Q:quit",
                      _body(app, app._draw_status))
        app.set_lang("hu")
        self.assertIn("Tab:mozgás  ↑↓←→:állít  Enter:végrehajt  F10:menü  Ctrl+Q:kilép",
                      _body(app, app._draw_status))
        app.STATUS_KEYS = "F1:mine"
        body = _body(app, app._draw_status)
        self.assertIn("F1:mine", body)
        self.assertNotIn("Tab:mozgás", body)

    def test_help_popup_footer_from_table(self):
        app = App(cols=100, rows=34, lang="de")
        lines = ["line %d" % i for i in range(80)]
        _, frames = _drive(app, ["ESCAPE"], lambda: app.help_popup(lines))
        body = _body(app, frames[0])
        self.assertIn(" ↑↓ blättern · beliebige Taste: schließen ", body)

    def test_no_baked_english_left_in_library(self):
        phrases = ["Enter/Space: activate", "Type to filter", "Enter: open list",
                   "Esc: Cancel", "Enter: run", "open calendar", '"Yes"', '"No"',
                   '"OK"', '"Help"', '"Commands"', '"Path"', '"Mo", "Tu"',
                   "calendar.month_name", "All files",
                   "Tab:move  ↑↓←→:adjust  Enter:do  F10:menu  Ctrl+Q:quit",
                   "↑↓ scroll · any key: close"]
        src_dir = os.path.join(REPO, "console_ui")
        hits = []
        for f in os.listdir(src_dir):
            if not f.endswith(".py"):
                continue
            with open(os.path.join(src_dir, f), encoding="utf-8") as fh:
                for no, line in enumerate(fh, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    for p in phrases:
                        if p in line:
                            hits.append("%s:%d: %s" % (f, no, p))
        self.assertEqual(hits, [])


class MenuTests(_Base):
    def test_lang_menu_lists_available_and_switches(self):
        with tempfile.TemporaryDirectory() as d:
            _hu_table(d)
            i18n.add_dir(d)
            from console_ui.menus import lang_menu
            items = lang_menu()
            labels = [it["label"].replace("&", "") for it in items]
            self.assertEqual(labels[0], "English")
            self.assertIn("Magyar", labels)
            hot = [it["label"].split("&")[1][0].lower() for it in items]
            self.assertEqual(len(hot), len(set(hot)))
            app = App(cols=100, rows=34)
            items[labels.index("Magyar")]["action"](app)
            self.assertEqual(app.lang, "hu")


class SpecTests(_Base):
    def setUp(self):
        super().setUp()
        self.d = tempfile.TemporaryDirectory()
        _hu_table(self.d.name)
        with open(os.path.join(self.d.name, "en.json"), "w", encoding="utf-8") as fh:
            json.dump({"_meta": {"language": "English", "code": "en", "locale": "en-GB",
                                 "direction": "ltr", "decimal": ".", "group": ","},
                       "form.save": "Save", "page.title": "Cluster"}, fh)
        with open(os.path.join(self.d.name, "hu.json"), encoding="utf-8") as fh:
            hu = json.load(fh)
        hu.update({"form.save": "Mentés", "page.title": "Fürt"})
        with open(os.path.join(self.d.name, "hu.json"), "w", encoding="utf-8") as fh:
            json.dump(hu, fh)
        i18n.add_dir(self.d.name)

    def tearDown(self):
        self.d.cleanup()
        super().tearDown()

    def test_key_resolves_and_writes_back(self):
        from console_ui.widgets import Widget
        i18n.load("hu")
        w = Widget.from_spec({"kind": "button", "x": 1, "y": 1, "label": "@form.save"})
        self.assertEqual(w.label, "Mentés")
        self.assertEqual(w.to_spec()["label"], "@form.save")
        self.assertEqual(w.to_spec(), Widget.from_spec(w.to_spec()).to_spec())

    def test_literal_at_escaped(self):
        from console_ui.widgets import Button, Widget
        w = Widget.from_spec({"kind": "label", "x": 1, "y": 1, "text": "@@home"})
        self.assertEqual(w.text_, "@home")
        self.assertEqual(w.to_spec()["text"], "@@home")
        b = Button(0, 0, "@home")            # built in code, literal '@'
        self.assertEqual(b.to_spec()["label"], "@@home")
        self.assertEqual(Widget.from_spec(b.to_spec()).label, "@home")

    def test_code_built_widget_dumps_literals(self):
        from console_ui.widgets import Button
        self.assertEqual(Button(0, 0, "Save").to_spec()["label"], "Save")

    def test_page_title_key(self):
        from console_ui.pages import SpecPage
        from console_ui.spec import load_page
        i18n.load("hu")
        doc = {"title": "@page.title", "widgets": []}
        self.assertEqual(SpecPage(doc).title, "Fürt")
        load_page(doc)                        # title key must not break loading
        self.assertEqual(SpecPage({"title": "@@x", "widgets": []}).title, "@x")

    DOC = {"title": "@page.title",
           "widgets": [{"kind": "button", "x": 1, "y": 1, "label": "@form.save"}]}

    def test_language_switch_rebuilds_mounted_spec_page(self):
        from console_ui.pages import PageManager, SpecPage
        app = App(cols=100, rows=34, lang="en")
        pm = PageManager(app)
        page = SpecPage(self.DOC)
        pm.goto(page)
        first = app.widgets[0]
        self.assertEqual(first.label, "Save")
        self.assertEqual(page.title, "Cluster")
        app.set_lang("hu")
        self.assertIsNot(app.widgets[0], first)         # rebuilt, not patched
        self.assertEqual(app.widgets[0].label, "Mentés")
        self.assertEqual(page.title, "Fürt")
        self.assertEqual(len(app.focus_list), 1)
        i18n.set("en")
        self.assertEqual(app.widgets[0].label, "Save")
        self.assertEqual(page.title, "Cluster")

    def test_explicit_spec_page_title_survives_switch(self):
        from console_ui.pages import PageManager, SpecPage
        app = App(cols=100, rows=34, lang="en")
        pm = PageManager(app)
        page = SpecPage(self.DOC, title="X")
        pm.goto(page)
        i18n.set("hu")
        self.assertEqual(page.title, "X")
        self.assertEqual(app.widgets[0].label, "Mentés")
        page.title = "Y"                                 # writers still work
        self.assertEqual(page.title, "Y")

    def test_page_manager_without_page_ignores_switch(self):
        from console_ui.pages import PageManager
        app = App(cols=100, rows=34, lang="en")
        PageManager(app)
        i18n.set("hu")                                   # no page mounted: no-op
        self.assertEqual(app.widgets, [])


class ToolTests(unittest.TestCase):
    def test_check_reports_missing_and_stub_writes_file(self):
        import subprocess
        tool = os.path.join(REPO, "tools", "i18n_check.py")
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "en.json"), "w", encoding="utf-8") as fh:
                json.dump({"_meta": {"language": "English", "code": "en", "locale": "en-GB",
                                     "direction": "ltr", "decimal": ".", "group": ","},
                           "a": "x {n}", "b": "y"}, fh)
            with open(os.path.join(d, "hu.json"), "w", encoding="utf-8") as fh:
                json.dump({"_meta": {"language": "Magyar", "code": "hu", "locale": "hu-HU",
                                     "direction": "ltr", "decimal": ",", "group": " "},
                           "a": "z", "c": "extra"}, fh)
            r = subprocess.run([sys.executable, tool, d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("hu: missing b", r.stdout)
            self.assertIn("hu: extra c", r.stdout)
            self.assertIn("hu: placeholders a", r.stdout)
            r = subprocess.run([sys.executable, tool, "--stub", "de", d],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(os.path.join(d, "de.json"), encoding="utf-8") as fh:
                de = json.load(fh)
            self.assertEqual(de["_meta"]["code"], "de")
            self.assertEqual(de["b"], "y")
            r = subprocess.run([sys.executable, tool, os.path.join(REPO, "console_ui", "i18n")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class TestKeyPlaceholder(_Base):
    """t()'s own first parameter is positional-only, so a message may use a
    {key} placeholder without a 'multiple values for argument' TypeError."""

    def test_key_placeholder_kwarg(self):
        # Unknown message id: t() falls back to filling the id itself.
        self.assertEqual(i18n.t("Key: {key}", key="k1"), "Key: k1")

    def test_plural_accepts_key_placeholder(self):
        self.assertEqual(i18n.plural("{n} x {key}", 2, key="k"), "2 x k")

    def test_plural_takes_n_by_keyword(self):
        self.assertEqual(i18n.plural("{n} x {key}", n=2, key="k"), "2 x k")
        with self.assertRaises(TypeError):      # not silently overridden
            i18n.plural("{n}", 1, n=5)


if __name__ == "__main__":
    unittest.main()

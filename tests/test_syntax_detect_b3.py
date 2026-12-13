"""Detection of the B3 languages (dockerfile, makefile, powershell, spl):
name, alias and extension through ``engine.find_language``, and the
``filenames`` / ``first_line`` declarations of the definition files (the
filename and shebang matching itself lives in the detect module, phase A4).
"""
import json
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.syntax import engine  # noqa: E402

LANGS = os.path.join(REPO, "console_ui", "syntax", "langs")

KEYS = {
    "dockerfile": ["dockerfile", "docker", "containerfile", "Dockerfile", ".dockerfile"],
    "makefile": ["makefile", "make", "mk", "Make", ".mk", ".mak", ".make"],
    "powershell": ["powershell", "ps1", "pwsh", "psm1", "PowerShell", ".ps1", ".psm1", ".psd1"],
    "spl": ["spl", "splunk", "splunk-spl", "Splunk", ".spl"],
}
FILENAMES = {
    "dockerfile": ["Dockerfile", "Containerfile"],
    "makefile": ["Makefile", "GNUmakefile", "makefile"],
    "powershell": [],
    "spl": [],
}
FIRST_LINES = {
    "dockerfile": [("# syntax=docker/dockerfile:1", True), ("FROM python:3.12 AS base", True),
                   ("FROM scratch", True), ("from x", False), ("#!/bin/sh", False)],
    "makefile": [("#!/usr/bin/make -f", True), ("#!/usr/bin/env gmake", True), ("#!/bin/sh", False)],
    "powershell": [("#!/usr/bin/env pwsh", True), ("#!/usr/bin/pwsh -NoProfile", True),
                   ("#Requires -Version 5", True), ("#!/bin/bash", False)],
    "spl": [],
}


def _raw(name):
    with open(os.path.join(LANGS, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


class TestDetectB3(unittest.TestCase):
    def test_find_language(self):
        for name, keys in KEYS.items():
            for key in keys:
                with self.subTest(language=name, key=key):
                    lang = engine.find_language(key)
                    self.assertIsNotNone(lang)
                    self.assertEqual(lang.name, name)

    def test_no_collisions(self):
        for key in ("sh", "bash", "py", "docker-compose", ".txt"):
            lang = engine.find_language(key)
            self.assertTrue(lang is None or lang.name not in KEYS, key)

    def test_plain_text_has_no_definition(self):
        for key in ("text", "txt", "plain", "plaintext", ".txt"):
            self.assertIsNone(engine.find_language(key), key)

    def test_declared_filenames(self):
        for name, files in FILENAMES.items():
            with self.subTest(language=name):
                self.assertEqual(_raw(name).get("filenames", []), files)

    def test_declared_first_lines(self):
        for name, cases in FIRST_LINES.items():
            pats = _raw(name).get("first_line", [])
            with self.subTest(language=name):
                self.assertEqual(bool(pats), bool(cases))
                for line, want in cases:
                    got = any(re.search(p, line) for p in pats)
                    self.assertEqual(got, want, line)

    def test_extensions_start_with_dot(self):
        for name in KEYS:
            for ext in _raw(name).get("extensions", []):
                self.assertTrue(ext.startswith("."), ext)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""
syntax_check.py: lint console_ui syntax definitions (schema 1, docs/guide/en/programmer/syntax-files.md).

    python tools/syntax_check.py [FILE|DIR ...] [--json] [--rust [--strict]]

Without paths it checks console_ui/syntax/langs. A directory means every
*.json in it (not recursive). Prints one line per problem
(``<file>: state 'x' rule n: ...``) and exits 1 when there is any problem,
0 when all files are clean. ``--json`` prints one JSON object instead:
``{"files": n, "ok": bool, "problems": [{"file": ..., "message": ...}]}``.

``embed`` language names are checked against the names and aliases of the
files being checked plus the shipped definitions.

``--rust`` adds, per valid definition, which programs (one per state, a
param state with a sample param, one per embed end guard) the Rust tokenizer
kernel takes and which leave their lines to the Python engine and why
(``console_ui.syntax._rust.report``), and the classes of lines the kernel
declines (non-ASCII lines under a case-insensitive pattern, and so on).
Informational: the exit code is the linter's, unless ``--strict``, which
also exits 1 when any program is Python-only. Without the compiled kernel
only the pattern translation is checked. With ``--json`` the object gains
``"rust": {name: [{"program", "rust", "reason", "declines"}, ...]}``.
"""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from console_ui.syntax import engine  # noqa: E402

LANGS_DIR = os.path.join(REPO, "console_ui", "syntax", "langs")


def _files(paths):
    out, missing = [], []
    for p in paths:
        if os.path.isdir(p):
            out += sorted(os.path.join(p, f) for f in os.listdir(p)
                          if f.endswith(".json"))
        elif os.path.isfile(p):
            out.append(p)
        else:
            missing.append(p)
    return out, missing


def _names(files):
    """Language names and aliases declared by *files* (unparsable files and
    files without a name are skipped; their problems come from check())."""
    names = set()
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            if isinstance(data.get("name"), str):
                names.add(data["name"])
            al = data.get("aliases")
            if isinstance(al, list):
                names.update(a for a in al if isinstance(a, str))
    return names


def run(paths):
    """-> (number of files, [(file, message), ...])."""
    files, missing = _files(paths)
    problems = [(p, "%s: no such file or directory" % p) for p in missing]
    shipped, _ = _files([LANGS_DIR]) if os.path.isdir(LANGS_DIR) else ([], [])
    known = _names(files) | _names(shipped)
    for f in files:
        for msg in engine.check(f, languages=known):
            problems.append((f, msg))
    return len(files), problems


def rust_report(paths, problems):
    """{language name: report} for every valid file among *paths*."""
    from console_ui.syntax import _rust
    files, _ = _files(paths)
    bad = {f for f, _ in problems}
    out = {}
    for f in files:
        if f in bad:
            continue
        try:
            lang = engine.load_language(f)
        except (OSError, ValueError):
            continue
        out[lang.name] = _rust.report(lang)
    return out, _rust.available()


def _print_rust(rep, kernel):
    print("Rust tokenizer kernel: %s" % ("checked with the compiled kernel" if kernel
                                         else "not available, translation checked only"))
    for name in sorted(rep):
        progs = rep[name]
        py = [p for p in progs if not p["rust"]]
        print("%s: %d/%d programs in Rust" % (name, len(progs) - len(py), len(progs)))
        for p in py:
            print("  python-only %s: %s" % (p["program"], p["reason"]))
        classes = {}
        for p in progs:
            for d in p["declines"]:
                classes[d] = classes.get(d, 0) + 1
        for d in sorted(classes):
            print("  declines %s (%d program(s))" % (d, classes[d]))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    flags = {"--json", "--rust", "--strict"}
    as_json = "--json" in argv
    rust = "--rust" in argv or "--strict" in argv
    strict = "--strict" in argv
    paths = [a for a in argv if a not in flags] or (
        [LANGS_DIR] if os.path.isdir(LANGS_DIR) else [])
    n, problems = run(paths)
    rep, kernel = rust_report(paths, problems) if rust else ({}, False)
    if as_json:
        obj = {"files": n, "ok": not problems,
               "problems": [{"file": f, "message": m} for f, m in problems]}
        if rust:
            obj["rust"] = rep
            obj["rust_kernel"] = kernel
        print(json.dumps(obj, indent=2))
    else:
        for _, m in problems:
            print(m)
        if not problems:
            print("%d file(s) clean" % n)
        if rust:
            _print_rust(rep, kernel)
    if problems:
        return 1
    if strict and any(not p["rust"] for progs in rep.values() for p in progs):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
i18n_check.py — parity report for console_ui string tables.

    python tools/i18n_check.py DIR [DIR ...]        report; exit 1 on any finding
    python tools/i18n_check.py --stub xx DIR        write DIR/xx.json from DIR/en.json

Each DIR holds one <code>.json per language; en.json is the source of truth.
Findings: missing key, extra key, placeholder set differs, non-string value,
bad _meta. Stub: copies en.json, sets _meta.code (language/locale left for
the translator to fill), never overwrites an existing file.
"""
import json
import os
import re
import sys

PH = re.compile(r"\{(\w+)\}")


def _load(d):
    out = {}
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                out[f[:-5]] = json.load(fh)
    return out


def check(d):
    tables = _load(d)
    findings = []
    en = tables.get("en")
    if en is None:
        return ["%s: no en.json" % d]
    en_keys = {k for k in en if k != "_meta"}
    for code, tb in tables.items():
        m = tb.get("_meta") or {}
        if m.get("code") != code:
            findings.append("%s: _meta.code %r" % (code, m.get("code")))
        for f in ("language", "locale", "direction"):
            if not m.get(f):
                findings.append("%s: _meta.%s missing" % (code, f))
        keys = {k for k in tb if k != "_meta"}
        for k in sorted(en_keys - keys):
            findings.append("%s: missing %s" % (code, k))
        for k in sorted(keys - en_keys):
            findings.append("%s: extra %s" % (code, k))
        for k in sorted(keys & en_keys):
            if not isinstance(tb[k], str):
                findings.append("%s: not a string %s" % (code, k))
            elif sorted(PH.findall(tb[k])) != sorted(PH.findall(en[k])):
                findings.append("%s: placeholders %s" % (code, k))
    return findings


def stub(d, code):
    src, dst = os.path.join(d, "en.json"), os.path.join(d, code + ".json")
    if os.path.exists(dst):
        raise SystemExit("%s exists; refusing to overwrite" % dst)
    with open(src, encoding="utf-8") as fh:
        tb = json.load(fh)
    tb["_meta"] = dict(tb.get("_meta") or {}, code=code, language="", locale=code)
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(tb, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print("wrote", dst)


def main(argv):
    if len(argv) >= 3 and argv[0] == "--stub":
        stub(argv[2], argv[1])
        return 0
    if not argv:
        print(__doc__)
        return 2
    rc = 0
    for d in argv:
        for line in check(d):
            print(line)
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

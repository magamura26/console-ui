#!/usr/bin/env python3
"""
build_guide.py: check the guide sources and build the single-file HTML viewer.
Python twin of tools/build-guide.ps1 (same checks, same output shape).

Sources:  docs/guide/en/SUMMARY.md, the pages under docs/guide/en/,
          and the template docs/guide/viewer.tpl.html.
Output:   docs/guide/consoleui-guide.html (UTF-8, no BOM).

Checks (all run before any build): every page listed in SUMMARY.md exists;
every .md file under en/ is listed (no orphans); every relative .md link
resolves to a page inside en/; every #anchor names a heading of the target
page (slugs as the viewer template makes them).

    python3 tools/build_guide.py            check, then build
    python3 tools/build_guide.py --check    check only, write nothing

Exit code 0 when every check passes (and the build, if any, succeeded), else 1.
Standard library only.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(ROOT, "docs", "guide")
EN = os.path.join(GUIDE, "en")
SUMMARY = os.path.join(EN, "SUMMARY.md")
TEMPLATE = os.path.join(GUIDE, "viewer.tpl.html")
OUT = os.path.join(GUIDE, "consoleui-guide.html")
PLACEHOLDER = "__GUIDE_JSON__"

problems = []


def problem(where, line, msg):
    problems.append("FAIL %s:%d: %s" % (where, line, msg))


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def lines(text):
    return re.sub(r"\r\n?", "\n", text).split("\n")


def slug(t):
    s = re.sub(r"<[^>]+>", "", t.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "s"


def heading_ids(text):
    used, fence = set(), False
    for l in lines(text):
        if fence:
            if re.match(r"^```\s*$", l):
                fence = False
            continue
        if l.startswith("```"):
            fence = True
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", l)
        if m:
            b = n = slug(m.group(2))
            k = 1
            while n in used:
                k += 1
                n = "%s-%d" % (b, k)
            used.add(n)
    return used


def join_path(base, rel):
    out = base.split("/")[:-1] if "/" in base else []
    for seg in rel.split("/"):
        if seg in ("", "."):
            continue
        if seg == ".." and out and out[-1] != "..":
            out.pop()
        else:
            out.append(seg)
    return "/".join(out)


def main(argv):
    check_only = "--check" in argv
    for p in (SUMMARY, TEMPLATE):
        if not os.path.isfile(p):
            print("FAIL %s:0: file not found" % p)
            return 1
    files = set()
    for d, _dirs, names in os.walk(EN):
        for n in names:
            if n.endswith(".md"):
                rel = os.path.relpath(os.path.join(d, n), EN).replace(os.sep, "/")
                if rel != "SUMMARY.md":
                    files.add(rel)

    parts, entries, listed, part = [], [], set(), None
    for no, l in enumerate(lines(read(SUMMARY)), 1):
        m = re.match(r"^#\s+(.*?)\s*$", l)
        if m:
            if m.group(1) != "Summary":
                part = {"title": m.group(1), "items": []}
                parts.append(part)
            continue
        m = re.match(r"^(\s*)[-*]\s+\[([^\]]+)\]\(([^)]+)\)\s*$", l)
        if not m:
            continue
        depth, title, path = len(m.group(1)) // 2, m.group(2), m.group(3).strip()
        if part is None:
            part = {"title": "", "items": []}
            parts.append(part)
        if join_path("", path) != path:
            problem("en/SUMMARY.md", no, "page path '%s' is not normalized" % path)
        if path in listed:
            problem("en/SUMMARY.md", no, "page '%s' is listed more than once" % path)
            continue
        listed.add(path)
        if path not in files:
            problem("en/SUMMARY.md", no, "page not found: %s" % path)
        item = {"title": title, "path": path}
        if depth > 0:
            item["depth"] = depth
        part["items"].append(item)
        entries.append(path)

    for f in sorted(files - listed):
        problem("en/" + f, 1, "page is not listed in SUMMARY.md")

    texts = {f: read(os.path.join(EN, f)) for f in files}
    ids = {f: heading_ids(t) for f, t in texts.items()}
    for f in sorted(files):
        fence = False
        for no, l in enumerate(lines(texts[f]), 1):
            if fence:
                if re.match(r"^```\s*$", l):
                    fence = False
                continue
            if l.startswith("```"):
                fence = True
                continue
            scan = re.sub(r"`[^`]+`", "", l)
            for m in re.finditer(r"\[([^\]]+)\]\(([^)\s]+)\)", scan):
                raw = m.group(2)
                if re.search(r"[\x00-\x20\x7f-\x9f]", raw) or re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I) \
                        or raw.startswith("/"):
                    continue
                path, _, frag = raw.partition("#")
                if not path:
                    target = f
                elif path.endswith(".md"):
                    target = join_path(f, path)
                    if target == ".." or target.startswith("../"):
                        problem("en/" + f, no, "link leaves en/: %s" % raw)
                        continue
                    if target not in files:
                        problem("en/" + f, no, "broken link: %s (no page %s)" % (raw, target))
                        continue
                else:
                    continue
                if frag and frag not in ids[target]:
                    problem("en/" + f, no, "missing anchor: %s (no heading '%s' in %s)" % (raw, frag, target))

    if problems:
        print("\n".join(problems))
        return 1
    if check_only:
        print("OK")
        return 0

    tpl = read(TEMPLATE)
    if tpl.count(PLACEHOLDER) != 1:
        print("FAIL docs/guide/viewer.tpl.html:0: placeholder %s must occur once" % PLACEHOLDER)
        return 1
    data = {"parts": parts, "pages": {p: texts[p] for p in entries}}
    js = json.dumps(data, ensure_ascii=False, indent=2)
    js = js.replace("</", "<\\/").replace("<!--", "\\u003c!--")
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        f.write(tpl.replace(PLACEHOLDER, js))
    print("OK wrote %s (%d pages)" % (os.path.relpath(OUT, ROOT), len(entries)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

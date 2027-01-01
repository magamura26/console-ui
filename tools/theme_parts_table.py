#!/usr/bin/env python3
"""
theme_parts_table.py: the table of theme parts for the guide, from the catalogue.

``parts_table()`` returns the Markdown table of every part of
``console_ui.themes.PARTS``: the part, its slots, and the role that paints
each slot when a theme says nothing. A part that is like another one is
written with that part's name and the slots that differ from it. The guide page
``docs/guide/en/programmer/themes-i18n.md`` holds that text between the two
marker lines below, and ``tests/test_theme_parts.py`` fails when the two
differ.

    python3 tools/theme_parts_table.py            print the table
    python3 tools/theme_parts_table.py --write    rewrite it in the guide page
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, "docs", "guide", "en", "programmer", "themes-i18n.md")
BEGIN = "<!-- parts-table:begin -->"
END = "<!-- parts-table:end -->"


def parts_table():
    """The Markdown table, one row per part, no trailing newline."""
    sys.path.insert(0, ROOT)
    from console_ui import themes
    rows = ["| Part | Slots (default role) |", "|---|---|"]
    for name, slots in themes.PARTS.items():
        like = themes.like_of(name)
        shared = themes.PARTS[like] if like else {}
        cells = ["`%s` (`%s`)" % (slot, role) for slot, role in slots.items()
                 if shared.get(slot) != role]
        if like:
            cells.insert(0, "like `%s`" % like)
        rows.append("| `%s` | %s |" % (name, ", ".join(cells)))
    return "\n".join(rows)


def page_table(text):
    """The table text the guide page holds between the markers, or None."""
    a, b = text.find(BEGIN), text.find(END)
    if a < 0 or b < a:
        return None
    return text[a + len(BEGIN):b].strip("\n")


def main(argv):
    table = parts_table()
    if "--write" not in argv:
        print(table)
        return 0
    with open(PAGE, encoding="utf-8", newline="") as f:
        text = f.read()
    nl = "\r\n" if "\r\n" in text else "\n"
    a, b = text.find(BEGIN), text.find(END)
    if a < 0 or b < a:
        print("markers missing in " + PAGE)
        return 1
    new = text[:a + len(BEGIN)] + nl + table.replace("\n", nl) + nl + text[b:]
    with open(PAGE, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

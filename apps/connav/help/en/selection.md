# Selection

[Contents](index.md)

Most file commands work on the marked entries. When none is marked, they work on the entry under the cursor.

## Marking by hand

| Key | What it does |
|---|---|
| `Insert` | mark or unmark the entry and go down |
| `Shift+Up`, `Shift+Down` | mark while moving; also with `PgUp`, `PgDn`, `Home`, `End` |
| `Shift+Num+` | mark all |
| `Shift+Num-` | unmark all |
| `Ctrl+M` | bring back the last selection of this folder |

## Marking by mask

| Key | What it does |
|---|---|
| `+` or `Num+` | mark what fits a mask |
| `-` or `Num-` | unmark what fits a mask |
| `*` or `Num*` | turn the selection round |

The plain characters `+`, `-` and `*` work only while [the command line](shell.md#the-command-line) is empty. With text on the line they are typed there. The mask field keeps your earlier masks.

## Masks

A mask is compared with the names.

- `*` stands for any text, `?` for one character: `*.txt`
- A comma separates several masks: `*.py,*.c`
- What follows `|` is left out: `*.py,*.c|test*`

A mask has at most 1000 characters. The same masks work in the [filter](views.md#filter), in [find](find.md), in [copy and move](files.md#copy-and-move) and in [compare](compare.md).

## After a job

When a [job](jobs.md) has finished, what it did is unmarked. What failed or was left out stays marked, so you can try it again.

"Copy the full paths" in the Files menu copies the paths of the marked entries.

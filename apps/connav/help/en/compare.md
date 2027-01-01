# Compare and synchronise

[Contents](index.md)

`Shift+F3` compares two folders and shows the result in a window. Nothing is changed by a compare.

## Compare the panels

"Compare panels" in the Commands menu is the quick way. It marks what differs in the two panels, without looking into folders. Any key stops it.

## The compare form

| Field | What it does |
|---|---|
| Left, Right | the two folders |
| Folders in them too | also compare what is below |
| Compare the size, the time | what makes two files different |
| Same time within | times closer than this are equal; 2 seconds at first |
| Add to the right | shift the times on the right, in seconds or as `+1:00` |
| Compare the contents | no, byte by byte, by SHA-256 sums, or as text |
| Text: ignore blanks | for the compare as text |
| Only files, Not the files, Not the folders | [masks](selection.md#masks) |
| Go through links | also compare what links lead to |

## Signs

| Sign | Meaning | Key that shows only these |
|---|---|---|
| `=` | equal | `1` |
| `>` | newer on the left | `2` |
| `<` | newer on the right | `3` |
| `≠` | different, neither is newer | `4` |
| `L` | only on the left | `5` |
| `R` | only on the right | `6` |
| `?` | not compared | `7` |
| `…` | not yet compared | `8` |
| `-` | taken out of the result | `e` |

`0` shows all again.

## In the compare window

| Key | What it does |
|---|---|
| `Enter` or `F3` | show the [difference](#the-difference-of-two-files), the file or the folder |
| `F5` | copy to the right |
| `F6` | copy to the left |
| `F8` or `Delete` | delete; asks for the side when both have it |
| `F2` or `s` | [synchronise](#synchronise) |
| `Insert` or `Space` | mark a row |
| `Ctrl+A`, `u` | mark all that is shown, unmark all |
| `x`, `i` | take rows out of the result, put them back |
| `F7` | put rows into a [temp panel](temp.md) |
| `Right`, `Left` | unfold and fold a folder |
| `*`, `/` | unfold and fold all |
| `t` | a list without folders |
| `Ctrl+R` | compare again |
| `l`, `k` | show the log, stop |
| `Escape` | close |

ConNAV keeps up to 8 results of compares and duplicates. "Results of the compares" in the Commands menu opens them again.

## Synchronise

`F2` asks for a rule:

- make the right side like the left one, or the left like the right
- bring what is new or newer to the right, to the left, or to both sides

The rule is for all rows of the result, also for those the window does not show. `F5`, `F6` and `F8` are for the marked rows, or the one under the cursor.

Each of them first shows a plan: how many files are copied, replaced and deleted, each step, and what is left out. Nothing is copied or deleted before you choose Run. Cancel is the default.

The plan has these options: deleted files go to [the trash](files.md#the-trash), the times are kept, and an error is asked about or left out.

When something changed in the folders since the compare, ConNAV says so and offers to compare again.

## What a synchronise leaves alone

- A link is never copied or deleted.
- A mount inside a compared folder is one row and is never entered.
- When one folder is inside the other, nothing can be copied or deleted.

[Known limits](safety.md#limits-of-compare-and-find) has the rest.

## The difference of two files

`Enter` on two files shows their lines side by side. This works for files up to 2 MiB.

| Key | What it does |
|---|---|
| `n` or `F7` | next change |
| `N` or `Shift+F7` | previous change |
| `m` or `F2` | side by side, or one below the other |
| `e` | show all lines |
| `c` | show only the changes |
| `Escape`, `F3` or `F10` | close |

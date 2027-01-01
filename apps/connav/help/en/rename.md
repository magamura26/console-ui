# Rename many files

[Contents](index.md)

`Alt+F5` gives all [marked entries](selection.md) new names by a rule. The form shows the new names before anything is done. To rename one entry, use `Shift+F6`; see [One entry, a new name](files.md#one-entry-a-new-name).

## Name and extension

The fields Name and Extension are made of text and these parts:

| Part | What it stands for |
|---|---|
| `[N]` | the old name |
| `[N2-5]` | characters 2 to 5 of the old name |
| `[E]` | the old extension |
| `[C]` | the counter |
| `[P]` | the folder the entry is in |

Example: Name `holiday-[C]` and Extension `[E]` give `holiday-1.jpg`, `holiday-2.jpg` and so on.

## Search and replace

"Search for" and "Replace with" work on the new name. With "It is a pattern" the search is a regular expression. "Case does not count" finds upper and lower case alike.

## Upper and lower case

"Case of the name" and "of the extension" are each one of: keep, lower, UPPER, Title, First.

## Counter

"Counter from" is the first number, "Step" the distance to the next, "Digits" the smallest number of digits. The counter follows the order of the panel, so [sort the panel](views.md#order) first.

## Preview

The form shows the first new names and counts how many change, stay, or cannot be done. "List…" shows them all. A name can be refused because two entries would have it, because it is taken, or because it is no valid name.

No entry is replaced by a rename. When a pattern is very slow, ConNAV asks whether to go on; it can take up to ten minutes, and `Escape` ends it.

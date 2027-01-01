# Find files

[Contents](index.md)

`Alt+F7` finds files by name and by content. To find a folder by name, use `Alt+F10`; see [Find a folder](places.md#find-a-folder).

## The form

| Field | What it does |
|---|---|
| Mask | the names to find; see [Masks](selection.md#masks) |
| Containing | a text the file must hold; empty: names only |
| This is | text, a pattern, or hex bytes |
| Case counts | upper and lower case are different |
| Whole words | the text must be a word of its own |
| Every line that has it | one result for each line, not one for each file |
| Encoding | the encoding of the text |
| In | this folder, the marked entries, both panels, or all drives |
| Levels below | how deep to go; empty: all levels |
| Folders too | also find folders by name |
| Go through links | also look behind links |

"Filter…" adds size, date and attributes, as in the [filter of a panel](views.md#filter). The form keeps your last 30 masks and texts.

A link that leads to a server is entered only after you say yes. A search keeps up to 100,000 results.

## Results

Results come while the search runs.

| Key | What it does |
|---|---|
| `Enter` | go to the file in the panel |
| `F3` | view it at the line that was found |
| `F4` | edit it |
| `F5` | put the results into a [temp panel](temp.md) |
| `Ctrl+C` | copy the full paths |
| `l` | show the log |
| `Delete` | stop the search |
| `Alt+F7` | new search |
| `Escape` | close |

"Search results" in the Commands menu opens the results again.

## Patterns

With "a pattern" the text is a regular expression. When a pattern with a counted repeat, such as `\w{200}`, is too large, ConNAV names a number that can be used.

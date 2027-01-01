# Temp panels

[Contents](index.md)

A temp panel is a list of entries that are in other folders. What a command does there, it does with those entries. There are ten temp panels, 0 to 9. Each holds up to 100,000 rows and is kept until the next run.

## Open a temp panel

- "Temp panel" in the Commands menu asks for the number.
- `tmp:1` on [the command line](shell.md#the-command-line) opens number 1.
- The list of [locations](places.md#locations) has the ones that hold something.

`Enter` or `Ctrl+PgUp` goes to the folder of the entry under the cursor.

## Fill it

| From | How |
|---|---|
| a panel | `Ctrl+S` sends the marked entries; `F5` or a drop does the same when the other panel is a temp panel |
| [search results](find.md#results) | `F5` |
| a [compare](compare.md) | `F7` |
| [duplicates](duplicates.md) | `F5` |
| a list file | `Enter` on a file that ends in `.temp`, with one path in each line, up to 8 MiB |
| a command | `tmp:<command`, or `tmp:2<command` for number 2; one path in each line |

A command that fills a list may run for five minutes and write 8 MiB.

## Delete in a temp panel

`F8` asks what you mean: take the rows off the list, or delete the entries. `Shift+Delete` deletes the entries for good. See [Delete](files.md#delete).

Nothing can be made or moved into a temp panel.

## Entries that wait

Nobody has seen the entries that come from a list file or a command. Those that lead to a server wait until you say yes to each one. "Look at entries that wait" in the Commands menu asks about them.

## Entries that are gone

An entry that is not there keeps its row, because its disk may come back. `Ctrl+R` takes such rows off.

## Write or empty the list

- "Write the list to a file" in the Commands menu writes the paths, one in each line.
- "Empty this temp panel" takes all rows off, after a question. The entries stay.

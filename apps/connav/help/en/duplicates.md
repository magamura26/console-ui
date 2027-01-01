# Duplicates

[Contents](index.md)

"Find duplicates" in the Commands menu finds files with the same content, in one folder or in two. It deletes nothing.

## The search form

| Field | What it does |
|---|---|
| Folder | where to look |
| Second | a second folder; may be empty |
| Files are the same when | all bytes are equal, or the SHA-256 sums are equal |
| Empty files too | also list files without content |
| Folders in them too | also look below |
| Only files, Not the files, Not the folders | [masks](selection.md#masks) |

## The groups

Each group is a set of equal files. Its head shows the size, the number of files, and how much space the copies take.

| Key | What it does |
|---|---|
| `Enter` | go to the file |
| `F3` | view it |
| `F5` | put files into a [temp panel](temp.md) |
| `l` | show the log |
| `Delete` | stop the search |
| `Escape` or `F10` | close |

## Delete the copies

1. Press `F5` and choose "All but the first file of each group".
2. Open the temp panel and check the list.
3. Mark what you do not need and press `F8`. Choose "Delete the entries".

See [Delete in a temp panel](temp.md#delete-in-a-temp-panel).

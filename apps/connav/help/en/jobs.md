# Jobs

[Contents](index.md)

Copying, deleting, packing and similar work runs as a job. You can go on working while it runs.

## While a job runs

A job that takes longer than a moment shows a box. In it you can pause the job, send it to the background, or cancel it. What is done when you cancel stays done.

The right end of the [key bar](panels.md#key-bar) shows the number of jobs. A click on it opens the list.

## The list of jobs

`Shift+F12` opens the list. In [desk mode](desk.md) "Jobs window" in the Window menu keeps it open as a window. The keys are the same.

| Key | What it does |
|---|---|
| `Enter` | show the job, or its log when it has ended; also answers its question |
| `p` | pause, or go on |
| `l` | show the log: what failed and what was left out |
| `Delete` | cancel the job, or remove an ended one from the list |

## Questions and errors

A job in the background does not open a dialog over your work. The key bar says that a job asks, and a message names the key. Open the list and press `Enter` on the job to answer.

- When a name is taken, see [When the name is taken](files.md#when-the-name-is-taken).
- On an error, choose Retry, Skip, Skip all or Cancel. `Escape` cancels the job.

## Quitting

When you quit while jobs work, ConNAV asks:

| Answer | What happens |
|---|---|
| Wait, then quit | ConNAV ends when the jobs have ended |
| Cancel them, then quit | the jobs are stopped first |
| Stay | nothing changes; this is the default |

"Quit now" is offered only when a cancelled job does not end. It can leave a half-written file.

## Left-over files

A job that was killed can leave files behind. Parts of a copy have `.connav-part` in their name, replaced files `.connav-old`. "Left-over files" in the Commands menu lists them. ConNAV removes nothing by itself.

| Key | What it does |
|---|---|
| `Enter` | go to the file |
| `Delete` | put this one into the trash, after a question |
| `F8` | put all into the trash, but none with `?`, `*` or "old" |
| `F6` | give an "old" file its name back |

- `?` marks a file that may be your own.
- `*` marks a file that was written a moment ago.
- "old" had the name before it was replaced. It can be the only copy.
- An edited copy has changes that are nowhere else. It comes from the [editor](view.md#edit-a-file) after a crash.

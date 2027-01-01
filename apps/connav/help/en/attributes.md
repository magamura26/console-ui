# Attributes and checksums

[Contents](index.md)

`Ctrl+A` shows and changes owner, group, rights, flags and times of the [marked entries](selection.md).

## The attributes dialog

Only what you change in the dialog is changed. `[?]` means "as it is": the entries differ, or nobody looked at them. An empty time means the same.

| Part | What it has |
|---|---|
| Info | what kind of file it is |
| Owner, Group | a list of the accounts of this machine; type to search |
| Permissions | boxes for read, write and execute, and the same as a number with three or four digits |
| Flags | Immutable, Append, and "All flags…" for the rest the file system has |
| Times | access, writing; on Windows also creation |

On Windows there are the boxes Read-only, Hidden, System and Archive in the place of rights and flags. "All attributes…" has the others.

`Tab` goes from field to field, `Space` turns a box, `Enter` sets the changes, `Escape` leaves. For more than one entry, or a folder, ConNAV shows the changes and asks.

## Folders and links

- "What is in folders too" changes everything below the marked folders. Every box begins with `[?]` then.
- "X only where one is" sets the execute right only for folders and for files that have one already.
- "The link itself" is on at first. Switch it off to change what the link leads to.

## Times

A time is a date and `hh:mm:ss.ms`, or `now`, or empty. The buttons work on the row with the arrow:

- Original: the time it had
- Current: `now`
- Blank: empty, so it stays as it is

## Names of owners

The names come from the files of this machine. An account that is not there is shown as a number. With "Ask the directory service" the system is asked, which can ask a server.

On a [server](remote.md) owner and group are numbers, and you type a number. Entries of a server that are marked together with others keep their owner and group.

## Checksums

"Checksum" in the Files menu makes sums of the marked files, and of all files in marked folders. Choose SHA-256, MD5 or CRC-32.

- The sums go into a file in this folder, in the form of `sha256sum` and `md5sum`.
- Without a file they are shown in a list: `Enter` copies one, `F5` copies all. In a [temp panel](temp.md) and in an [archive](archives.md) there is only the list.

"Verify checksums" checks such a file. It lists what was changed, is missing or could not be read. `Enter` goes to the file.

## Size of folders

`F3` on a folder counts its size. "Size of folders" in the Files menu does this for all marked folders. The size is shown in the size column and in the status row until you leave the folder or open [quick view](view.md#quick-view). "over" in front of it means that something could not be counted. Links are not followed. The [order by size](views.md#order) does not use these numbers.

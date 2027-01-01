# Archives

[Contents](index.md)

An archive opens like a folder. You can walk in it, view files and copy them out.

## Open an archive

- `Enter` opens a file whose name says that it is an archive.
- `Ctrl+PgDn` looks at the content, whatever the name is.
- `zip:` or `tar:` with a path on [the command line](shell.md#the-command-line) opens one too.

`Ctrl+PgUp` in the top folder of an archive leaves it.

## Which formats

| Format | Read | Made | Changed |
|---|---|---|---|
| zip | yes | yes | yes |
| tar, tar.gz | yes | yes | no |
| tar.bz2, tar.xz | yes | no | no |

7z, rar, zstd, encrypted archives and archives in several files are not read.

## Pack

`Shift+F1` packs the [marked entries](selection.md) into a new archive, at first in the folder of the other panel. The form has the name, the format (zip, tar or tar.gz) and the level from 0 to 9; 6 is usual. The ending of the name and the format follow each other.

## Extract

`Shift+F2` unpacks the marked archives, or the one under the cursor. The form has the destination, [the rule for names that are taken](files.md#when-the-name-is-taken) and whether to keep the times. In an open archive `F5` copies the marked files out, and `Shift+F2` does the same.

## Change a zip

You can copy into a zip, delete from it and edit files in it. The zip must be on this machine, must not be a link, and must not be inside another archive. Each such [job](jobs.md) writes the whole zip again.

There is no trash in an archive: what you delete there is gone.

## What is left out

- A member that would land outside the destination folder is left out, and a message says so.
- Links in an archive are not opened.
- When an archive unpacks to more than 100 times its size and more than 64 MiB, ConNAV asks first.

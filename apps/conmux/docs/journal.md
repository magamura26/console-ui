# conmux job journal, version 1

Every job of the job host (`conmux/jobhost.py`, protocol "Jobs") writes a journal, so that a job interrupted by a `kill -9` of the host, a server crash or a reboot resumes where it stopped instead of starting over. Code: `conmux/journal.py`.

## Files

- `<state dir>/jobs/<job id>.journal`: the journal of a job that has not ended (running, paused, waiting, or interrupted). Created 0600 with `O_EXCL | O_NOFOLLOW` (`paths.open_private`) in the 0700 jobs directory of the 0700 state dir; the directory is `fsync`ed after the creation.
- `<state dir>/jobs/<job id>.done`: the same file after the job ended (done, failed, cancelled): its last record is the final state. Renamed when the job ends, the directory `fsync`ed.
- Finished journals are kept 7 days (by mtime) for the jobs panel's history (`JR_LIST` `history`) and removed when the host starts and whenever a job ends (no timer).
- `<state dir>/jobs/<server name>.lock`: held (`flock`) by the one host of that server name.

A job id is `<YYYYmmddHHMMSS>-<host pid>-<n>`.

## Layout

```
magic      "conmux-journal 1\n"           17 bytes; the version is in the magic and the header
record*    [u32 length][u8 type][payload][u32 crc32(type byte + payload)]     little-endian
```

`length` counts the payload (at most 16 MiB). Records are appended with one `write` each on an `O_APPEND` descriptor: a killed host loses none that it wrote; a crash of the machine can lose the last ones, and a record torn by it (short, or a CRC that does not match) ends the journal: the reader stops there and a resumed job cuts the file at the end of the last intact record before it appends.

Integers inside payloads are unsigned LEB128 varints (`v`); `idx` is the index of the source in the job's `sources`; `rel` is the path below that source (raw bytes, empty for the source itself), the rest of the payload; JSON payloads are ASCII (paths as `os.fsdecode` strings: surrogate escapes keep bytes that are not UTF-8).

| Type | Code | Payload | Written |
|---|---|---|---|
| HEADER | 1 | JSON `{version: 1, job, spec: {op, sources, target, dests, options}, created, host_pid}` | first, then the file and the directory are `fsync`ed. `dests` are the resolved targets of copy/move (a resume must not resolve them again: the first run may have created the target directory) |
| DONE | 2 | `idx:v kind:u8 dlen:u8 size:v digest[dlen] rel` | after the entry is final and durable: copy after its target was renamed and the file system synced; `kind` `K_COPIED` 0, `K_MOVED` 1 (one rename, same file system), `K_SKIPPED` 2 (an answer or the `overwrite` option), `K_DELETED` 3, `K_HASHED` 4 (checksum job; `digest` = the hex digest), `K_LINKED` 5 (a hard link to an earlier copy), `K_SAME` 6 (a resume found the target equal to the source) |
| PART | 3 | `idx:v` + the part file's absolute path | before the part file is created (no `fsync`): what a cancel or the end of a resumed job removes when the file is still there |
| PROGRESS | 4 | `idx:v offset:v size:v mtime_ns:v ino:v rel` | for a file over 8 MiB, every 64 MiB copied, after `fdatasync` of the part file: the first `offset` bytes are on disk; `size`, `mtime_ns` (two's complement, 64 bits) and `ino` are the source's when its copy began |
| VERIFIED | 5 | `idx:v size:v rel` | move across file systems: the target is renamed, synced and verified (size; digest with `verify`); the source is removed next |
| REMOVED | 6 | `idx:v rel` | move: the source is gone. Always after the VERIFIED of the same entry (a kill test checks the order in every journal) |
| STATE | 7 | JSON summary of the job (protocol "Jobs") | when the job ends; followed by a `u32` footer = the STATE record's length, so the history reads it from the end of the file |
| ANSWER | 8 | JSON `{kind, answer}` | an answer given "for all": a resume applies it again |
| RESUMED | 9 | JSON `{time, pid}` | each time the job is resumed |

The order of the guards: data `fsync`/`syncfs` -> rename -> directory `fsync`/`syncfs` -> verify -> DONE / VERIFIED -> (move) source removed -> REMOVED. No record describes data that is not on disk yet; no source is removed before its target is final and verified.

## Resume

Unfinished journals are listed as jobs in state `interrupted` when the host starts (only their headers are read). `JR_CONTROL {action: "resume"}` (the server does this for persistent jobs when the host says hello, see below) reads the whole journal:

- the **done set**: the hashes of every DONE and VERIFIED entry, `blake2b(idx "/" rel, 8 bytes)` as an `array('Q')`, sorted (in chunks of 2^18 merged, so a million entries do not become a list of a million ints) and searched with `bisect`: 8 bytes per finished file;
- the **partial files**: the last PROGRESS of each entry that has no DONE after it;
- the ANSWERs for all.

The job then walks its sources again. An entry in the done set is skipped (counted as done); for a move, its source, if it is still there, is removed when the target has the source's size and mtime (else it is copied again over its own target). An entry not in the done set whose target exists with the source's size and mtime (a DONE lost with the machine) counts as `K_SAME`. A large file with a partial record continues at `offset` when the source still has that size, mtime and inode and its part file holds at least `offset` bytes (the part is cut to `offset`); otherwise it starts over. When a resumed job ends, the part files its PART records name and that still exist are removed.

What is not kept across a resume: hard links between files of which only some were done (the rest are copied as files), and progress counters (they are counted again during the walk).

## Persistence and restore

**Persistent jobs.** A job is started *persistent* unless its options say `"persistent": false`; a START without the option gets the default from `<config dir>/jobs.json` (`{"persistent": true}` when the file is missing; the file must be the user's own and not writable by others, else it is ignored and the server log says why). The server writes the option into the START it sends, so the journal header records the decision made when the job started. When a job host says hello to a server (the server started it, or (re)connected to it), every job in state `interrupted` that is persistent is resumed by the server (`control resume`, `conmux/jobs_restore.py`); the others wait in the jobs panel for a yes (`JR_CONTROL resume`, or `cancel`). A snapshot of the server, the journal and the summary never move a job's target or change what it does: the header is the job.

**At server start** the server connects to `<runtime dir>/<name>.jobs.sock` when a host of its name runs, and starts a host only when unfinished journals (`*.journal`) wait in `<state dir>/jobs`; otherwise no host runs until the first job. The server the PTY host starts after a crash does the same, so it is linked to the host that kept running; a client that sends `JR_WATCH` again is asked every open question again (JE_QUESTION after the answer).

**`conmux upgrade`** keeps the server's connection to the host: its fd is made inheritable for the one `execve` (`--jobs-fd N`, cleared by the new process first thing) and the upgrade state carries the bytes read and not yet parsed, the bytes not yet sent, the requests waiting for an answer (those of clients as `(client id, req)`) and the watchers. The host does not notice: its events wait in the socket and the new process reads them, so a watching client misses none and does not watch again. The host numbers its events (`n` in every H_EVENT, passed on in JOB_EVENT bodies); a gap would be a lost event.

**The summary.** While no read-write client is attached to any session, the server notes what the jobs did: finished, failed (or cancelled), resumed after a restart, waiting (for a yes, or with an open question). The first read-write client that attaches gets one toast with the counts and the first two names of each ("jobs while nobody was attached: 1 finished (copy big); 1 resumed after a restart (copy big); 1 waits for a yes (copy small); the jobs panel shows them"); then the notes are dropped. They are kept in `<state dir>/notices/<server>.jobs.json` (0600 in a 0700 directory), so a restart before anybody attached loses none and a summary is shown once.

**After a reboot nothing runs until a server is started** (`conmux new`, `conmux attach`, `conmux restore`, `conmux new -A`). conmux installs nothing by itself; two ways to start one at login, without code:

- a `systemd --user` unit, `~/.config/systemd/user/conmux.service`, enabled with `systemctl --user enable --now conmux.service` (and `loginctl enable-linger $USER` to start it at boot without a login):

  ```ini
  [Unit]
  Description=conmux server (resumes persistent file-manager jobs)

  [Service]
  Type=oneshot
  RemainAfterExit=yes
  ExecStart=/usr/bin/python3 -m conmux restore
  ExecStop=/usr/bin/python3 -m conmux kill-server
  Environment=PYTHONPATH=/path/to/console_ui:/path/to/console_ui/apps/conmux

  [Install]
  WantedBy=default.target
  ```

  (`conmux restore` starts the daemon, which starts the job host when journals wait, and brings the saved sessions back; it exits with status 1 when there was nothing to restore: `ExecStart=-...` ignores that. A daemon without any session exits again after 5 s; a job host it started keeps running the resumed jobs to their end and then exits.)
- a line in `~/.profile` (or `~/.bash_profile`): `python3 -m conmux restore >/dev/null 2>&1 || true` (with `PYTHONPATH` set as above); it starts the server once per login when none runs and does nothing when one does.

## Archive jobs

The archive jobs write the same records:

- **extract**: `idx` is the archive's position in `sources`, `rel` the member's path as written below the target (after `base` is stripped). PART names each `.conmux-part` before it is created, each directory before it is made (so a resumed run gives the directories of a killed run their final modes) and the `.conmux-x-<random>` directory of an external tool (removed on resume); DONE `K_COPIED` after the batch holding the member is synced and renamed, `K_SAME` for a member a resume finds in place (size and mtime), `K_SKIPPED` for one skipped by an answer or the `overwrite` option. A resume skips the done members and extracts every other member from its start (a compressed archive is decoded again from its start: there is no offset into a deflate, bzip2 or xz stream to continue from).
- **pack**, **zip-add**, **zip-delete**: PART names the archive's `.conmux-part` (or the tool directory of a 7z pack); one DONE (`idx` 0, `rel` empty) after the archive is synced and in place. A resume starts the archive again.

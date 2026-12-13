# The `.cmrec` recording format, version 1

A conmux recording: what a pane showed, written only when it changed. The reference implementation is `conmux/cmrec.py` (format, reader), `conmux/recorder.py` (the encoder and the writers), `conmux/ring.py` (the flight recorder). All integers are little-endian; `varint` is unsigned LEB128 (7 bits per byte, low group first, at most 10 bytes); `zz` is a zigzag varint.

## File layout

```
magic      8 bytes   "CMREC\0\r\n"
hlen       u32       length of the header
header     hlen      JSON object, UTF-8
block*               zlib blocks, oldest first
index                footer index (missing after a crash)
trailer    20 bytes  u64 index offset, u32 crc32 of the index, "CMRECEND"
```

The header (keys a reader does not know are ignored):

| Key | Meaning |
|---|---|
| `version` | 1 |
| `codec` | cellcodec version of the DIFF and KEYFRAME frames (1) |
| `mode` | `"diff"` or `"stream"` |
| `cols`, `rows` | pane size when the recording started |
| `start` | wall-clock time (Unix seconds, float) of time 0 of the record clock |
| `pane`, `session`, `command`, `title` | where it came from |
| `input` | INPUT records may be present |
| `term` | `"xterm-256color"` |
| `source` | `"record"` (record-start), `"ring"` (save-replay, rewind-open), `"asciicast v2"` / `"asciicast v3"` (import) |
| `minutes` | save-replay: the span asked for, or null |

## Blocks

Records are grouped into blocks; each block is one complete zlib stream and decodes without any other block.

```
magic      4   "CMB1"
comp_len   u32 bytes of the zlib stream
raw_len    u32 bytes of the records once inflated
t0         u64 time of the first record (µs on the record clock)
t1         u64 time of the last record
nrec       u32 records in the block
flags      u32 0x01 F_KEY: the first record is a KEYFRAME; 0x02 F_MARK: holds a MARK
crc        u32 crc32 of the zlib stream
zlib       comp_len bytes
```

A writer closes a block at 64 KiB of raw records, before every KEYFRAME (a keyframe always starts a block, so `F_KEY` blocks are the seek points), and one second after the first record of the block (the flush timer of the server's loop, armed only while a block holds records). A crash therefore loses at most the last second, and an idle pane writes nothing.

## Records

```
len        u32  length of the payload
type       u8
payload    len  varint dt, then the body
crc        u32  crc32 of type byte + payload
```

`dt` is the time since the previous record of the same block (µs), or since `t0` for the first one. A record whose crc does not match ends the block for a reader (the tail is reported as damaged).

| Type | Code | Body |
|---|---|---|
| OUT | 1 | the PTY output, exactly as read (stream mode) |
| DIFF | 2 | `u8 flags` (bit 0: a title follows), [`varint len`, title UTF-8], then a cellcodec frame (`docs/cellcodec.md`) with the rows changed since the previous record, the cursor and the style and link definitions those rows introduce (`style_base` = styles the reader has) |
| RESIZE | 3 | `varint cols`, `varint rows` |
| KEYFRAME | 4 | `varint len`, meta JSON (`cols`, `rows`, `top`, `title`, `cwd`, `modes` as `console_ui.vt.Modes.as_dict()`, `region` [top, bottom] scroll region, `resync` true after records were lost), then a cellcodec **keyframe** (whole screen, the whole style and link tables) |
| MARK | 5 | `u8 kind` (`A` prompt, `B` command, `C` output, `D` done (OSC 133), `U` user bookmark), `varint line` (absolute line number), UTF-8 text (exit status, label) |
| INPUT | 6 | bytes written to the PTY (only when the recording asked for input, and never while the pane's terminal has ECHO off: `read -s`, password prompts, raw-mode programs) |
| EXIT | 7 | `zz status` (exit code, or minus the signal number) |

A DIFF applies to the state the records before it built: a reader keeps one `cellcodec.Mirror` and applies the KEYFRAME frames and the DIFF frames in order (a DIFF with another epoch than the mirror's is an error; the writer never produces one, because an epoch change always gives a KEYFRAME).

Modes. `diff` (default): KEYFRAME, DIFF, RESIZE, MARK, EXIT, INPUT. At most 30 records per second (4 while the pane's input passes 1 MiB/s); a burst that leaves the cells, the cursor and the title as they were writes nothing (one 64-bit hash per screen row, compared before a row is written). `stream`: OUT, KEYFRAME, RESIZE, MARK, EXIT, INPUT; OUT records carry every read of the PTY with its time, so asciicast export is lossless; the KEYFRAMEs (taken at the coalesced rate, never between the bytes of one read) make it seekable.

Keyframes. The first record of a recording is a KEYFRAME; another one follows after 30 s of activity, after 2 MB of raw records, when the pane's epoch changes (resize, alternate screen, reset, style table compaction) and when records were dropped (worker queue full; the sink then skips to that keyframe, which carries `resync`).

## Footer index

```
"CMIX"
count      u32
entry*     count times: u64 offset, u64 t0, u64 t1, u32 flags, u32 nrec, u16 dlen, digest (dlen bytes)
mlen       u32
marks      mlen bytes of JSON: [[t_us, kind, line, text], ...]
```

One entry per block, in file order. The digest is a Bloom filter of the lowercase character trigrams of the rows the block's records wrote (8 bits per trigram rounded up to a power of two between 64 and 32 768 bits, 3 probes: `h1 = crc32(t)`, `h2 = crc32(t, 0x5bd1e995) | 1`, bit `(h1 + i * h2) mod m` for `i` in 0..2; empty: unknown). The player's search decodes only blocks whose digest may hold every trigram of the needle. Files saved from the ring carry no digests (their blocks are all candidates).

The index is written when a recording is closed. Without it (a crash), a reader scans the block headers from the end of the header (one header read per block; blocks with `F_MARK` are inflated for the marks), stops at the first block whose header or crc is bad, and reports the file as not indexed.

## Seeking

To show time `t`: take the last `F_KEY` block with `t0 <= t`, apply its KEYFRAME, then every record up to `t` (moving forward inside the same key group continues from the current state). Measured on WSL (Python 3.9.21): a synthetic 1 h recording, 120x40 (a scrolling shell, full-screen redraws, three 20 s stretches of a 30 fps animation), seeks in 2.4 ms on average and 25 ms at worst (just before a keyframe inside an animation: about 900 diffs to apply).

## Flight recorder (ring)

Per pane, the same KEYFRAME, DIFF and MARK records go into a ring: a `memfd_create("conmux-ring-p<pane>", MFD_CLOEXEC)` of `4096 + cap` bytes mapped `MAP_SHARED` (`cap` 2 MiB by default; `CONMUX_FLIGHT_RECORDER=<KiB>` or `0` at server start, `set-option flight-recorder[-size]`, `flight-recorder {pane, on, size}`). The memfd and its pages exist only once the first block is written; pages are touched as blocks reach them, so an idle pane costs nothing and a busy one at most `cap + 4096` bytes.

```
0     header page
        magic        8   "CMRING\0\x01"
        version      u32 1
        header_size  u32 4096
        cap          u64 bytes of the data area
        tail         u64 offset (in the data area) of the oldest retained block
        head         u64 offset where the next block goes
        used         u64 bytes of the retained blocks
        blocks       u64 number of retained blocks
        origin       u64 wall-clock µs of time 0 of the block times
      at 128: u32 length + JSON {"pane", "command", "cols", "rows"}
4096  data area: blocks exactly as in a file (header + zlib), one after the other
```

A block that does not fit before the end of the data area is written at offset 0; when at least 4 bytes are left at the old end they read `"WRAP"`. Writing a block evicts the oldest blocks it overlaps, then every block at the front that is not `F_KEY`, so the ring always starts at a keyframe and any retained point can be rebuilt. The encoder starts a new key group (KEYFRAME, new block) when the current group passes an eighth of `cap`, so eviction costs at most about an eighth of the ring. The header fields are rewritten after every block; a reader walks `blocks` blocks from `tail`, jumping to 0 at `"WRAP"` or when fewer than a block header's bytes remain.

`ring.restore_state(fd) -> (keyframe bytes, [diff frame bytes, ...])`: the cellcodec keyframe of the last KEYFRAME and the frames of the DIFFs after it; a `cellcodec.Mirror` that applies them is the pane's screen as of the last block written (the records of the last second may still be in the server's memory). `ring.restore_records(fd)` returns the meta and all records of that key group (modes and title are in the KEYFRAME meta). The server hands the fd to the PTY host, and a restarted server redraws the panes with these.

`save-replay` and `rewind-open` copy the retained blocks (or the newest key groups covering the last N minutes) into a normal `.cmrec` (`source: "ring"`, mode `diff`) on the worker thread.

## Costs

The recorder never compresses or writes on the loop thread: blocks are handed to one worker thread (`conmux/worker.py`, queue capped at 32 MiB; a full queue drops the block, counts it and forces a keyframe). The loop thread hashes the rows a feed stamped and encodes the changed ones, at most 30 times a second per pane (4 while it floods). Measured on WSL (Python 3.9.21): a record of a full 100x60 scrolled screen costs 0.22 ms on the loop thread, a key echo 9 us; an idle pane writes 0 bytes and arms no timer (10 s window: file +0, ring +0, no wake-up); `yes` for 30 s at 200x60 leaves 10 278 bytes in a 2 MiB ring (a scrolled screen of `y` compresses to almost nothing); a 20 MB `cat` gives a 1 400-byte diff recording and a 279 KB stream recording.

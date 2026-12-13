# conmux security

## Threat model

- **Same uid is trusted.** The server serves only its own user: the socket lives in a 0700 directory of that user, and every accepted connection must pass `SO_PEERCRED` with the server's uid before a byte is read. Anyone who runs as that uid can already ptrace the server and read its memory; conmux does not defend against them. Read-only attach (`attach -r`) is a courtesy for screen sharing between that user's own terminals, not an access control.
- **Pane output is hostile.** Anything a pane prints can come from a file, a remote host or a log (`cat`, `ssh`, `tail -f`). It must not make the server type into the shell (no reply carries text the pane supplied), grow memory without bound (emulator limits), write the user's clipboard from a window nobody is looking at, or open arbitrary URLs.
- **Pastes are hostile.** Pasted text may hold `ESC [ 201 ~` to end the bracketed paste early and run the rest as typed commands; conmux removes it (and every ESC when the pane has bracketed paste off).
- **The filesystem is shared.** Files the server creates (socket, lock, log, spill files, recordings) are created so that another user cannot read them and a planted file or symbolic link is never followed.
- Out of scope: a hostile client of the same uid, denial of service by that user, side channels, and the security of the programs run in the panes.

## Security checklist

Each line is a rule conmux keeps and the test that checks it. Test names are relative to `apps/conmux/tests/` unless they start with `tests/` (the console_ui suite at the repository root).

| Line | Test |
|---|---|
| Runtime subdirectory created 0700, owned by the caller, not a symlink (`lstat`), not under `/mnt/<drive>`; `XDG_RUNTIME_DIR` itself may be 0777 | `test_security_paths.RuntimeDir.test_runtime_subdir_checks` (also `test_paths`, `test_server_daemon.TestForeground.test_runtime_dir_holds_socket_and_lock_only`) |
| Every accepted connection passes `SO_PEERCRED` (peer uid = server uid), else closed before any read | `test_server_daemon.TestInProcess.test_peer_of_another_uid_refused_before_any_read` |
| One server per socket name: `flock` held for the lifetime; the socket file is removed only by the lock holder | `test_security_server.SingleServer.test_socket_removed_only_by_lock_holder`, `test_server_daemon.TestStart.test_twenty_starters_one_server` |
| Frame length checked against 16 MiB before allocation; unknown type or malformed frame closes that connection only | `test_security_server.Protocol.test_malformed_frames_close_only_that_connection`, `test_proto.TestReader.test_oversize_length_before_allocation` |
| Read-only clients: INPUT and every COMMAND but detach (and `refresh-client`, `copy-range` and the reads of scripting) dropped; scrollback requests served | `test_security_server.ReadOnly.test_read_only_rules`, `test_multi_clients.ThreeClients.test_three_clients_of_different_sizes`, `test_scripting.TestReadOnly` |
| Scripting: pane text, titles and names reach a caller's terminal with control characters made visible and in JSON as valid ASCII; `capture-pane --ansi` carries SGR only; control mode is an ordinary connection (same-uid check, read-only rules); the scripting CLI loads no UI module | `test_scripting.TestCapture.test_hostile_text_is_made_visible`, `test_scripting.TestCapture.test_ansi_holds_sgr_and_nothing_else`, `test_scripting.TestSameUid`, `test_scripting.TestReadOnly`, `test_scripting.TestNoUiImported` |
| Statistics: the server counts what it counts anyway, arms no timer and does nothing between requests; the overlay asks only while it is open; read-only clients may ask | `test_stats.TestServerStats.test_nothing_runs_between_requests`, `test_stats.TestOverlay.test_closing_stops_the_requests_and_the_timer`, `test_stats.TestServerStats.test_read_only_clients_may_ask` |
| Process panel: `/proc` is read only when a client asks (a background thread, no timer); a process name or command line is data with control characters made visible, in text and JSON; no command sends a signal; a read-only attach client sees its own session's panes | `test_procs.TestServer.test_processes_are_data`, `test_procs.TestServer.test_no_timer_and_no_work_between_requests`, `test_procs.TestServer.test_signals_are_not_sent_and_there_is_no_such_command`, `test_procs.TestServer.test_read_only_clients_see_their_session_only` |
| Global search: bounded (results, time budget, one search per client, cancellable), runs in slices so the loop is never held for long, the timer lives only while it runs; a read-only attach client searches its own session only; result text and recording names are data with control characters made visible; recordings are opened only when they are regular files of the user | `test_gsearch.TestSearch.test_max_and_truncated` (`TestSearchSh`), `test_gsearch.TestSearch.test_time_budget`, `test_gsearch.TestSearch.test_one_search_per_client_and_cancel`, `test_gsearch.TestSearch.test_the_loop_stays_free_while_it_searches`, `test_gsearch.TestSearch.test_read_only_clients_search_their_session_only`, `test_gsearch.TestSearchSh.test_text_is_data`, `test_gsearch.TestRecordings.test_a_recording_that_is_not_ours_or_not_a_recording_is_skipped` |
| Emulator limits (32 parameters, values clamped, string bodies capped); 10^6 random chunks never raise | `tests/test_conui_vt_parser.py` `TestLimits` and `TestFuzz.test_random_chunks_never_raise_and_state_stays_bounded` (10^6 chunks with `CONUI_FUZZ=full`) |
| No reply carries pane-supplied text: title report, DECRQSS, OSC 52 read, ENQ not answered | `tests/test_conui_vt_replies.py` `TestNeverAnswered`; end to end: `test_security_pane.HostileOutput.test_hostile_queries_get_no_answer_on_the_pty` |
| Paste: `ESC [ 201 ~` cannot appear inside a bracketed paste; ESC stripped with bracketed paste off | `test_security_pane.Paste.test_paste_cannot_end_the_bracket` (also `tests/test_conui_keyenc_fuzz.py` paste tests) |
| OSC 52 write only to the client active on the pane's window, at most 100 KiB; OSC 52 read denied | `test_security_pane.Clipboard.test_osc52_write_only_to_the_active_client_capped`, `tests/test_conui_vt_replies.py` `TestClipboard.test_read_is_denied` |
| OSC 8 links: only `http`, `https`, `file` open, the URL shown before it is opened | `test_security_links.Links.test_scheme_allow_list_and_url_shown_first` (`conmux/links.py`; the client opens links through `links.open_link` only: `test_x7c_polish.LinkOpening`) |
| State dir 0700; recordings, spill files, log created 0600 with `O_EXCL \| O_NOFOLLOW` | `test_security_paths.PrivateFiles.test_state_dir_log_and_spill_files_private` (`paths.open_private`, used for the log and spill files); recordings: `test_rec_format.FormatTests.test_files_are_0600_and_never_overwritten`, `test_rec_format.FormatTests.test_a_symlink_is_not_followed` |
| INPUT recording off by default, nothing written while ECHO is off; status line shows recording | `test_rec_server.RecordTests.test_no_input_record_unless_asked`, `test_rec_server.RecordTests.test_read_s_leaves_no_input_record`, `test_client_record.RegistryTests.test_record_flag_enables_stop_and_shows_rec` |
| Flight-recorder memfds `MFD_CLOEXEC`, never passed to a pane | `test_ptyhost.HostProcess.test_no_fd_leaks_into_panes_and_all_fds_close_on_exec` (a pane holds its terminal and nothing else; every fd of the server and of the PTY host above 2 is close-on-exec; the ring memfds live in the host) |

### PTY host

The panes' processes belong to a second process, the PTY host (`conmux/ptyhost.py`), forked by the daemon before the emulator loads. It is the same uid, talks to the server over a private `SOCK_SEQPACKET` socketpair (no file in the filesystem, no peer check needed: only the two processes hold its ends) and holds the server lock while the server runs, so no second server starts beside it.

| What | Test |
|---|---|
| Panes are forked by the host, which runs no thread (never by a server that runs reader threads) | `test_ptyhost.HostProcess.test_pane_started_during_a_flood_is_forked_by_the_host`, `test_ptyhost.HostProcess.test_panes_are_children_of_the_host` |
| The host imports no emulator, codec or UI module | `test_ptyhost.HostProcess.test_host_loads_no_emulator_and_runs_no_thread` |
| fds received from the host are close-on-exec (`MSG_CMSG_CLOEXEC`, then `set_inheritable(False)`); the host closes every fd it inherited from the daemon but the socketpair and the lock (directory lock, readiness pipe) | `test_ptyhost.HostProcess.test_no_fd_leaks_into_panes_and_all_fds_close_on_exec` |
| Server stop ends the host and the panes; the host releases the lock first | `test_ptyhost.HostProcess.test_server_stop_ends_host_and_panes`, `test_mvp` |
| `upgrade`: the listening socket, the client sockets, the host socket, the lock and the state memfd are made inheritable for the one `execv` and cleared again by the new server first thing; the state memfd is `MFD_CLOEXEC`, read and closed at once; no pane is forked by the server, so none can inherit them | `test_upgrade.Upgrade.test_upgrade_keeps_panes_clients_screens_and_history` (after the upgrade no fd of the server or the host above 2 is inheritable; a pane started afterwards holds its terminal only) |
| Spill files reopened after an upgrade: only in the state dir, `O_NOFOLLOW`, regular files of the server's uid | `spill.SpillStore.from_state`, `test_upgrade.Upgrade.test_upgrade_during_a_flood_loses_nothing` (400 000 lines, part of them on disk, all there after the upgrade) |
| Crash restart: the host starts the new server itself (fork + exec of `python3 -m conmux.server --adopt`, same uid, `sys.executable`), handing down only the lock, the listening socket and its end of a fresh socketpair (inheritable in that child only, cleared by the new server); the panes' fds go over the socketpair. While no server runs, the host keeps the listening socket and the lock: no other process can bind the name or start a second server, and connecting clients wait in the backlog. A server that dies more than 3 times in 10 s is not started again (the panes are hung up); a crash of a server without panes ends the host | `test_crash_restart.CrashRestart.test_kill_9_with_busy_panes`, `test_crash_restart.CrashRestart.test_a_server_that_keeps_dying_is_given_up`, `test_crash_restart.CrashRestart.test_empty_server_crash_ends_the_host` |

## File-system service

The file manager's service (`conmux/fs.py`, protocol "File system") acts with the user's own rights, like the shells the same user starts through the same socket: it has no path sandbox, by design. What it guards:

| Rule | Test |
|---|---|
| FS messages only after `CAP_FS` was agreed; a malformed or unknown FS message (relative path, NUL in a path, unknown op, truncated) closes that connection only | `test_fs.Capability.test_cap_fs_negotiated_and_required`, `test_fs.Capability.test_malformed_and_unknown_fs_messages_close_only_that_connection` |
| Read-only clients may list, stat, read and watch; every FS_WRITE is refused (`read-only`) | `test_fs.Write.test_read_only_client_may_read_but_not_write` |
| An atomic write's temporary file is created 0600 with `O_EXCL \| O_NOFOLLOW` in the target's directory and gets the final mode only after its data is written and `fsync`ed; a failure or crash before the rename leaves the old file; a client that goes leaves no temporary file | `test_fs.Write.test_chunked_write_and_abort`, `test_fs.AtomicUnit.test_failed_rename_leaves_the_old_file_and_no_temp`, `test_fs.Write.test_server_killed_between_temp_write_and_rename_leaves_the_old_file` |
| A file changed since the client read it is not replaced unless the client says so | `test_fs.Write.test_refuses_a_file_changed_since_read` |
| Bounded per client: 16 listings, 64 watches, 8 open writes, 1024 rows per window, 1 MiB per read, 1024 queued watch events; a client flooding requests is not read until they drain | `test_fs.Listing.test_listing_limit_and_drop_on_disconnect` |
| FS_READ opens regular files only: a FIFO, socket or device is refused before any open for reading (`O_PATH` + `fstat`, then that inode reopened), so no read hangs and no device acts on an open; FS_WRITE refuses a target that is not a regular file | `test_fs_edge.FifosAndDevices.test_fifos_and_devices_are_never_opened_for_read` |
| Permission errors are answers (`permission`), never a crash; a directory readable but not searchable lists its names with `RF_ERROR` | `test_fs_edge.PermissionDenied.test_permission_denied` |
| Symbolic link loops end in `loop` (ELOOP from the kernel); the server never follows links itself while listing | `test_fs_edge.SymlinkLoops.test_symlink_loops` |
| Names that are not UTF-8 travel as raw bytes, are shown escaped (`\xNN`), and address the same file | `test_fs_edge.NotUtf8.test_names_that_are_not_utf8` |
| File names and contents are data: they are sent as bytes and never interpreted by the server | by construction (no FS path runs a command or reads a name as an instruction) |

## Extra features

Files conmux reads from the user's config directory are refused unless they are the user's own and nobody else can change them; files it writes are 0600 in 0700 directories. Pane output, titles and directory names are data: none of them is ever turned into a command line, a layout or a trigger.

| Rule | Test |
|---|---|
| Layout files are read only from `$XDG_CONFIG_HOME/conmux/layouts/` by a plain name (no path), must be regular files owned by the user, not writable by group or others, in a directory with the same rule, at most 256 KiB; a symbolic link to such a file is followed, nothing else is | `test_layouts.Files.test_names_are_plain`, `test_writable_by_others_is_refused`, `test_directory_writable_by_others_is_refused`, `test_foreign_owner_is_refused` (root only), `test_not_regular_not_json_too_large`; `test_x7_layouts_server.CommandLine.test_new_with_a_bad_layout_starts_nothing`; the client: `test_x7_client.LayoutFiles.test_loose_file_is_refused` |
| A layout is validated whole (unknown keys, types, limits: 64 windows, 64 panes a window, 16 deep, 4096 characters a string, no NUL, no control characters in a title or directory) before the first pane starts; the server validates again what a client sends; an invalid layout creates nothing | `test_layouts.Validator.*`, `test_x7_layouts_server.Files.test_invalid_layout_creates_nothing` |
| A layout command is words, never run through a shell by conmux; saving a layout writes only the declared command of a pane (never one read from the process list) and sanitises the title | `test_layouts.Dump.test_window_round_trips_through_the_validator`, `test_x7_layouts_server.Files.test_dump_round_trip` |
| Layout files are written 0600 in a 0700 directory, through a temporary name and a rename, `O_EXCL \| O_NOFOLLOW` | `test_layouts.Files.test_save_and_load_round_trip` |
| `select-layout`, `apply-layout`, `dump-layout`, `restore`, `list-saved`, `set-pane-command`, `sync-panes`, `sync-pane` are refused for read-only clients, as are `set-monitor` and the `trigger-*` commands (`trigger-list` shows commands of the user's file); only the reads of OSC 133 marks (`prompt-mark`, `command-output`, `shell-state`) are allowed; the list is `core.READONLY_COMMANDS`, which `test_security_server.ReadOnly` reads (one source of truth); a read-only client's INPUT is dropped before it can reach a synchronized group | `test_x7_layouts_server.Presets.test_read_only_client_cannot`, `test_x7_sync_server.Sync.test_read_only_client_cannot_switch_it_and_its_keys_do_not_arrive` |
| Synchronized input is never on by default, mirrors only keys and pastes (never mouse or focus), writes each pane's own encoding, and switches off when a member pane ends without the user asking | `test_x7_sync_server.Sync.test_off_by_default`, `test_each_pane_gets_the_key_encoded_for_its_own_modes`, `test_a_pane_that_ends_by_itself_switches_it_off` |
| The saved-sessions file is written 0600 in a 0700 directory (`<state dir>/resurrect`) through a temporary file (`O_EXCL \| O_NOFOLLOW`) and a rename; a stale temporary file of a crashed run does not block it | `test_x7_resurrect_pure.Saved.test_atomic_write_is_private_and_leaves_no_temp`, `test_x7_resurrect_server.Saving.test_saved_on_change_privately_without_a_periodic_timer` |
| It is read like a layout file and more strictly: a regular file of the user, not writable by others, not a link, at most 8 MiB, validated whole (names, sizes, every layout); any damage restores nothing, is logged, and never stops the server | `test_x7_resurrect_pure.Saved.*`, `test_x7_resurrect_server.Damage.*` |
| What is saved comes from the server's model only: directories from OSC 7 or `/proc`, titles stripped of control characters, commands only when declared; nothing a pane printed (screens, scrollback) is in the file, and a command is never read from the process list | `test_x7_resurrect_server.Saving.test_no_command_is_guessed_from_what_runs`, `test_x7_resurrect_pure.Snapshot.test_scrollback_and_screens_are_not_in_it` |
| `conmux shell-init` only prints a snippet (never opens an rc file); the snippet runs only inside a conmux pane and only once; the marks are read from the emulator (alternate screen marks are not taken) and cut to 64 characters, and answer only numbers (lines, status, seconds) | `test_x7_shell_pure.Shell.test_snippets_are_text_only`, `test_bash_snippet_parses`, `test_x7_shell_server.ShellMarks.*` |
| `triggers.json` is read only from the user's config directory: a regular file of the user, not writable by group or others, in a directory with the same rule, at most 256 KiB, validated whole; an invalid or loose file leaves no trigger from it active and never stops the server (`O_NONBLOCK`: a FIFO planted there cannot hang the server) | `test_x7_triggers_pure.TriggerFile.*`, `test_x7_monitors_server.Triggers.test_bad_files_leave_the_server_up_and_no_triggers_active` |
| Triggers come only from that file or from `trigger-add` by a read-write client; pane output can match one and nothing else: it never defines a trigger, never supplies a command word (the matched line is only in `CONMUX_MATCH`; a command is an argument list started without a shell) | `test_x7_monitors_server.Triggers.test_pane_output_cannot_define_a_trigger_or_change_the_file`, `test_a_command_gets_the_line_in_the_environment_never_in_its_words`, `test_x7_triggers_pure.Triggers.test_messages_name_the_key_about_a_command_string` |
| A flood that matches every line cannot start a process per line or stall the loop: at most 256 finished lines and 0.4 ms of matching per read of a pane, one action per trigger and pane per `min_interval`, one command at a time per trigger and four in all, killed after 60 s; toast text is cut to 200 characters without control characters | `test_x7_monitors_server.Triggers.test_a_flood_that_matches_every_line_starts_few_processes_and_does_not_stall`; `bench/x7_triggers.py` |
| Monitors and triggers are refused for read-only clients; nothing is armed (no timer, no CPU) while no monitor is on | `test_x7_monitors_server.Monitors.test_bad_arguments_and_read_only`, `test_x7_monitors_server.Idle.test_no_cpu_and_no_timer_while_no_monitor_is_armed` |

## Floating panes and popups

A popup runs a command the user gave (the prompt of the client, or the argument list of `conmux popup`): an argv, never a shell command line, started by the server's PTY host like any pane. Nothing a pane prints chooses what a floating pane runs, where it is or how big.

| Rule | Test |
|---|---|
| `float`, `popup`, `float-pane`, `sink-pane`, `float-toggle`, `float-move`, `float-resize` and `resize-pane` of a floating pane are refused for read-only clients (they see the floating layer, they cannot change it); the one list of reads (`core.READONLY_COMMANDS`) does not hold them | `test_x7c_floats_server.TwoClients.test_read_only_clients_see_floats_but_cannot_change_them`, `test_security_server.ReadOnly.test_read_only_rules` |
| Geometry is bounded: arguments are checked (integers in range, percentages 1 to 100, argv a list of strings without NUL), a rectangle is clamped to the window on every use, at most 16 floating panes per window, the program inside gets at least 1 x 1 cells | `test_x7c_floats_server.Floats.test_bad_arguments`, `test_move_and_resize_are_clamped_to_the_window`, `test_at_most_16_floats_per_window` |
| A popup's title, its command and its output are data: the title in the frame is drawn as text (the client draws it with `Screen.text`, which never interprets it), `list-panes` and `capture-pane` make control characters visible as for every pane | `test_scripting.TestCapture.test_hostile_text_is_made_visible` (same path) |
| A floating pane is not saved in layout files or the saved sessions (nothing a popup ran is written to disk) | `test_x7c_floats_server.Floats.test_dump_layout_says_what_it_leaves_out` |

## Overview

| Rule | Test |
|---|---|
| The overview is drawn only while some client has it open: no timer and no work otherwise; closing it, or the client's connection ending, ends the timer | `test_x7c_overview_server.Overview.test_no_timer_and_no_work_while_no_overview_is_open`, `test_open_ticks_twice_a_second_and_close_ends_it`, `test_a_closed_connection_ends_the_ticks` |
| Bounded: `w` 8-80, `h` 3-24, at most 64 windows and 32 768 glyphs per message, nothing sent while the client has output queued, nothing when the picture is unchanged | `test_the_message_is_bounded`, `test_an_unchanged_screen_sends_nothing_a_change_sends_one_message` |
| Pane text never reaches the client (only dots; the one label is a constant); window names have control characters made visible; a malformed message is ignored by the client | `test_window_names_are_data`, `test_x7c_overview_client.Panel.test_bad_messages_are_ignored` |
| A read-only client may open it (it reads what every client of its session sees) and cannot switch windows | `test_a_read_only_client_may_open_it`, `test_x7c_overview_client.Panel.test_a_read_only_client_looks_but_does_not_switch` |

## Links, paste, status line and themes

| Rule | Test |
|---|---|
| A link opens only through `links.open_link`: scheme `http`, `https` or `file`, no control characters or spaces, at most `MAX_OPEN` (1000) characters (the confirmation shows the whole URL), and only after the user saw the URL (and the link's text, control characters made visible) in a confirmation whose default is Cancel; a refused URL is shown with its control characters as `\xNN` | `test_x7c_polish.LinkOpening.test_only_http_https_and_file_open`, `test_control_characters_and_long_urls_are_refused_and_shown_visibly`, `test_the_confirmation_shows_the_url_and_the_text`, `test_cancel_is_the_default`, `test_link_text_is_data` |
| The opener starts `xdg-open` with the URL as one list argument (no shell, own session, output discarded), else copies the URL to the clipboard; a failing `xdg-open` falls back to the clipboard | `test_x7c_polish.DefaultOpener.*` |
| Ctrl+click and the copy-mode key act on the client's own mirror (a read-only client may open links; nothing goes to the server or the pane); a plain click never opens one | `test_x7c_polish.LinkOpening.test_a_read_only_client_may_open_links`, `test_a_plain_click_on_a_link_does_not_open_it`, `test_the_key_on_the_link_under_the_copy_cursor` |
| Tests never open a URL: the opener is replaced in them | `test_x7c_polish.linked` (`app.link_opener`) |
| A multi-line paste into a pane whose program has not turned bracketed paste on asks first (count, first lines with control characters visible; default Cancel); never when bracketed paste is on; a read-only client pastes nothing (the server drops it too) | `test_x7c_polish.Paste.*`, `test_x7c_polish_e2e.EndToEnd.test_paste_asks_without_bracketed_paste`, `test_security_pane.Paste` (the escape that ends a bracket is still removed by the server) |
| Status line segments come from the user's own config; a literal `text:` segment and the pane title are drawn with control characters made visible; a bad block is ignored piece by piece | `test_x7c_polish.StatusLine.*` |
| A theme changes colours only (the 16 ANSI colours of the panes follow the theme, with 3:1 contrast against its background); nothing a pane prints chooses it | `test_x7c_polish.Themes.*` |

## Job host

The job host (`conmux/jobhost.py`, protocol "Jobs") copies, moves and deletes with the user's own rights, like the shells; it has no path sandbox. What it guards:

| Rule | Test |
|---|---|
| JOB messages only after `CAP_JOBS` was agreed; a read-only client may list and watch, every start, control and answer is refused (`read-only`); read-only watchers do not count as attached, so they cannot hold a job's questions open | `test_jobhost.ThroughServer.test_jobs_routed_events_and_read_only_rules`, `test_jobs_control.DetachedThroughServer.test_a_detached_job_follows_its_policy` |
| The host runs as the user and refuses raised privileges (`euid != uid` or `egid != gid`); chown is refused before the job starts unless the user may (own uid; a group the user is in) | `test_jobhost.Small.test_mkdir_symlink_chmod_chown` (refusal), `jobhost.main` (privileges) |
| The host imports no emulator and no UI module | `test_jobhost.Process.test_status_modules_rss_and_idle`, `test_jobhost.ThroughServer.test_jobs_routed_events_and_read_only_rules` |
| One host per server name (`flock` in the 0700 state dir); its listening socket is 0600 in the runtime dir and accepts only the same uid (`SO_PEERCRED`) | `test_jobhost.Process.test_second_host_refused_and_reconnect_on_the_socket` |
| A cross-file-system move deletes a source only after its target is complete, renamed, synced and verified (size, digest with `verify`), and only when the source did not change since it was read | `test_jobhost.Move.test_move_across_file_systems`, `test_jobhost.Move.test_move_keeps_a_source_that_changed` |
| A tree delete never follows a symbolic link (directories opened `O_NOFOLLOW` relative to their parent and checked to be the inode their entry named) and does not cross a mount point unless the job says so | `test_jobhost.Delete.test_delete_tree_never_follows_links`, `test_jobhost.Delete.test_delete_a_symlink_to_a_directory_removes_the_link_only` |
| Job journals are 0600 (`paths.open_private`: `O_EXCL \| O_NOFOLLOW`) in the 0700 `jobs` directory of the state dir; a journal record is written only after the data it describes is on disk, and no REMOVED record (a moved source is gone) precedes the VERIFIED record of its target | `test_jobs_kill.ResumeLargeFile.test_resume_continues_from_the_last_offset`, `test_jobs_kill.KillResume.test_kill_at_random_points_then_resume` (100 kills, journal order checked), `test_jobs_kill.JournalUnit` |
| Targets are written as `.conmux-part` files and renamed only when complete and on disk: a crash leaves no half-written file under the final name | `test_jobhost.Copy.test_large_file_equal_and_metadata_kept` |
| Names that are not UTF-8 travel as raw bytes (surrogate-escaped in JSON) and are copied, moved and trashed by their bytes | `test_jobhost.Copy.test_tree_with_odd_names_links_fifo_hardlinks`, `test_jobhost.Delete.test_trash` |

## Jobs panel and the file manager extras

| Line | Test |
|---|---|
| F8 deletes to the trash (`trash: true`); deleting for good (Shift+F8, or the check box) names what it deletes and says it cannot be brought back; overwriting is the dialog's explicit choice (default: ask per file); every job runs in the job host, is journaled (except the read-only queries) and can be cancelled | `test_client_jobs.Start` |
| A read-only client sees the jobs panel and the toasts and sends no START, CONTROL, ANSWER or results request; the host side refuses them too | `test_client_jobs.Panel.test_read_only_client_sees_the_panel_but_controls_nothing`, `test_jobs_control` |
| File names, matched lines, messages are data: every dialog, list, toast and preview draws them through `fm_model.display_name` (control characters and bytes that are not UTF-8 shown as `\xNN`); an input line is never pre-filled with an unprintable value | `test_client_jobs.Start.test_names_with_odd_bytes_travel_and_are_shown_escaped`, `test_client_find.Results.test_names_that_are_not_text_are_shown_escaped_and_work`, `test_client_rename.Plan.test_names_that_are_not_text_are_data`, `test_client_hotlist.Hotlist.test_the_panel_draws_names_safely` |
| The user menu (`usermenu.json`) is read only when the file and its directory are the user's and not writable by others, is a regular file and at most 256 KiB, else refused with a message; its command line holds no control character; every placeholder value is quoted with `fm_model.shell_word` (printable ASCII, checked with a real `sh`); the line is typed into the companion shell and never run by conmux | `test_usermenu`, `test_client_hotlist.UserMenu` |
| The hotlist file is written atomically with mode 0600 in a 0700 directory and read with the same ownership checks | `test_usermenu.Hotlist` |
| `rename` replaces nothing: a target that exists refuses the job at the start, at run time `renameat2(RENAME_NOREPLACE)` refuses it for that pair; a swap goes through a temporary name | `test_jobops.Rename` |
| `find`, `du`, `verify`, `compare` read only, never follow a symbolic link into a tree (`Walk`, `lstat`, `scandir`), keep a bounded number of rows, and keep no journal; a regular expression is searched in lines of at most 16 KiB (a pattern that backtracks catastrophically still holds the host: `re` cannot be interrupted) | `test_jobops.Find`, `Du`, `Verify`, `Compare` |
| `verify` reads the files a checksum file names and answers ok / mismatch / missing / error: an oracle for the user's own files only, as the host runs as the user | `test_jobops.Verify` |
| `chmod` from the attributes dialog sends only the bits that were changed (`set` / `clear`); recursive changes ask first and say how many items and what they change; `chown` is refused by the host unless the user may do it | `test_client_attrs.Flow` |

## Viewer

| Rule | Test |
|---|---|
| File contents are data: the viewer draws control characters as visible glyphs (Unicode control pictures), invalid bytes as U+FFFD one per byte, and never writes a byte of the file to the terminal as it is; names in titles go through `fm_model.display_name` | `tests/test_conui_widgets_view.py` (console_ui: control pictures, invalid UTF-8), `test_client_fm.Panels.test_names_are_drawn_escaped` |
| A 10 GB file costs the blocks shown: at most two 64 KiB blocks for the first screen, a few more after End (no whole-file read, no client memory per file beyond 64 cached blocks) | `test_fm_view_e2e.ViewerEndToEnd.test_huge_sparse_file_follow_quick_view_reattach`, `test_client_view.Viewer.test_only_the_blocks_shown_are_read` |
| A FIFO or device under the cursor is never opened (FS_READ's `not-regular`) | `test_fs_edge.FifosAndDevices.test_fifos_and_devices_are_never_opened_for_read` |
| A malformed `viewer` state in a patch (relative path, negative offset, unknown encoding, NUL in the search text, too long) changes nothing | `test_fm_model.Patches.test_viewer_and_quick_view_fields` |

## Archives as folders

Archive member names and contents are data, and archives come from anywhere (a download, a mail attachment). Browsing must not let one crash the server, hang a worker forever, take unbounded memory or write anything.

| Rule | Test |
|---|---|
| Nothing on the loop thread opens or reads an archive: FS_ARC runs on the worker pool like every FS request, and `conmux.archives` is imported on the first FS_ARC | `test_fs_archives.FsArcTest.test_listing_windows_sort_find_read_stat`; `fs.FsService._start` |
| A FIFO or device named like an archive is never opened (`O_PATH`, `fstat`, then that inode) | `test_archives.Formats.test_not_an_archive` |
| Hostile archives give per-member errors or one clean error: truncated streams, a tar member longer than the file, overlapping zip entries and lying sizes (refused when read), a pax header claiming gigabytes (a read cap while indexing), decompression bombs (a ratio cap while indexing), garbage behind archive magic, randomly damaged archives | `test_archives.Hostile` (every test) |
| Bounds: members indexed (then `truncated`), name length and depth (`skipped`), `..` members never listed (`unsafe`), nesting at most 3 levels (the protocol refuses a 4th), xz memory capped | `test_archives.Bounds.test_members_name_length_depth`, `test_archives.Formats.test_nested_archives_open_only_to_a_small_depth` |
| The index cache: `<state dir>/archives` 0700, files 0600 through `paths.open_private`, read with `O_NOFOLLOW` and only when a regular file of the user; a damaged, forged (valid checksum, bad arrays) or stale file is removed and rebuilt, never trusted; a planted link at the cache path is not followed | `test_archives.Cache` (every test) |
| Names are raw bytes and drawn through `fm_model.display_name`: control sequences in member names never reach the terminal; a zip name with a lying UTF-8 flag is shown escaped, not guessed | `test_archives.Formats.test_zip_and_raw_names`, `test_archives.Formats.test_zip_with_a_wrong_utf8_flag_is_shown_escaped` |
| External tools only when installed, found once through `shutil.which`, run with an argv list (never a shell); a missing tool hides its formats | `test_archives.Tools.test_missing_tools_only_hide_formats` |

## Archive jobs

Extraction writes what an untrusted archive says, so the job host checks every member itself (`conmux/jobops_archive.py`); the archive's word is never trusted for a path, a link, a type, a mode or a size.

| Rule | Test |
|---|---|
| Nothing is written outside the target: `..` members refused, absolute members written relative and reported, every path resolved one component at a time through directory fds opened `O_NOFOLLOW \| O_DIRECTORY`; a member through a symbolic link (outside or inside, also one the same archive made just before) or through a file is refused and reported | `test_jobops_archive.Traversal.test_hostile_tar_writes_nothing_outside`, `test_jobops_archive.Traversal.test_hostile_zip` |
| Symbolic links are created as links and never followed; hard links only to a file the job extracted (an absolute or `..` target refused) | the same tests |
| Devices, FIFOs and sockets are never created; modes are masked (no setuid, setgid, sticky; the umask); nothing is chowned | the same tests, `test_jobops_archive.Tools.test_fake_7z_extract_is_checked_like_our_own` |
| Bomb limits: declared sizes before writing, actual bytes while writing (a lying header is caught; zip CRCs checked), the compression ratio, the member count; a question with the ratio when someone is attached, the unattended policy otherwise; a 1 GB-of-zeros member is stopped without writing it | `test_jobops_archive.Bombs` (every test) |
| Files appear under their final names only complete and synced (`.conmux-part`, batch sync, rename); cancel and kill leave no half file; a resume equals a clean extract | `test_jobops_archive.Cancel.test_cancel_leaves_no_part_and_no_half_file`, `test_jobops_archive.Resume.test_kill_9_during_extract_then_resume_equals_a_clean_extract` |
| A zip is rewritten (add, delete) through `.conmux-part` and a rename, never in place, and not when it changed meanwhile or is damaged; a new archive never replaces a file made meanwhile | `test_jobops_archive.RoundTrip.test_zip_add_and_delete` |
| External tools: found once with `shutil.which`, argv lists only, output into a fresh directory inside the target that is then checked like an archive; a missing tool hides its formats (start-up does not fail) | `test_jobops_archive.Tools` (both tests), `test_archives.Tools.test_missing_tools_only_hide_formats` |
| Read-only clients browse and view archives but start no job (the server refuses JR_START; the client sends none) | `test_jobops_archive.ThroughServer.test_extract_through_the_server_and_read_only_refused`, `test_client_archive.Jobs.test_read_only_client_starts_no_job` |
| Nothing treats a member path as a real file path: an archive panel has no real folder (`path` unset), and find, folder sizes, checksums and verify, compare (either panel), multi-rename, attributes, symbolic links, make folder, the user menu, names and paths to the command line and the info panel are refused inside an archive with a note; F5 / Shift+F5 extract, F6 / Shift+F6 say members are not moved, F8 / Shift+F8 delete from a zip | `test_client_archive.Jobs.test_real_file_commands_are_refused_inside_an_archive`, `test_client_archive.Jobs.test_jobs_go_through_the_shared_jobs_link_and_its_limit_question` |
| The job host imports no UI module (archive code is standard library only) | `test_jobops_archive.Process.test_host_imports_no_ui_module_after_archive_jobs` |

## Editor

The server keeps a replica of every open editor and a swap journal per edited file (protocol "Editor sessions"). A client of the same uid is trusted in general, but EDIT_OPS are validated as if it were not, because they are replayed later (another client, the next server) and a broken client must not corrupt what others see.

| Rule | Test |
|---|---|
| EDIT / EDIT_OPS only after `CAP_FS`; EDIT_OPS from a client that does not write that session (a reader, a read-only client) closes that connection only | `test_fm_edit_e2e.MalformedOps.test_malformed_ops_close_only_that_connection_and_change_nothing` |
| Every record is checked before it touches the replica: lengths inside the record, minimal varints, known op, nothing after the cursor, edit spans and MULTI spans inside the text, the cursor inside the text after the change, inserts capped (256 MiB per record, 2^24 spans); a malformed batch closes that connection only and the replica is rebuilt from the journal, so it is as it was even when good records came first in the batch | `test_fm_edit_e2e.MalformedOps.test_malformed_ops_close_only_that_connection_and_change_nothing`, `test_edit_journal.Records.test_malformed_records_are_refused`, `test_edit_journal.Records.test_apply_checked_stops_at_the_first_bad_record_and_says_where`, `test_edit_journal.Records.test_fuzzed_records_never_raise_anything_but_value_error` |
| The server never holds a whole file: the replica is a piece table over its own descriptor of the file (an `mmap`), the journal is on disk, unsaved inserted bytes per file are capped at 256 MiB (a batch past it is refused whole and the writer told; the client refuses such edits before it makes them) | `test_client_edit.Editor.test_ops_are_split_at_record_boundaries`; the cap: `edit_server.EditService.on_ops` (no test fills 256 MiB) |
| One writer per file (per client and pane): a second client or pane gets it read-only and is told who writes; the lock goes with ED_CLOSE and with the writer's connection | `test_fm_edit_e2e.EditorEndToEnd.test_one_writer_per_file` |
| Swap journals: `<state dir>/swap` created 0700 (`paths._secure_dir`), each journal 0600 through `paths.open_private` (`O_CREAT \| O_EXCL \| O_NOFOLLOW`), reopened for recovery with `O_NOFOLLOW` and only when it is a regular file of the user; held with `flock` by the server that writes it, so a second server never writes or recovers it | `test_fm_edit_e2e.EditorEndToEnd.test_kill_9_of_the_client_then_reattach_elsewhere` (modes), `test_edit_journal.Files.test_journal_file_append_restart_lock` |
| A damaged or truncated journal is cut at its last whole frame (length, CRC32, records that parse) and replayed with the same record checks; where it was cut is reported, nothing raises | `test_edit_journal.Files.test_round_trip_and_every_cut`, `test_edit_journal.Files.test_headers_that_are_not_ours`, `test_fm_edit_e2e.EditorEndToEnd.test_orphaned_journals_recover_discard_changed_damaged` |
| A journal is never applied to a file that changed since it was written (size or mtime differ): the user can only discard it or keep it. Recovery is the user's answer, except for the pane whose model shows that file after an upgrade, a crash or a restore, when the journal's lineage is trusted (this server's own, handed on by `upgrade` or the PTY host, or that of a snapshot it restored); a journal of another lineage, or opened from another pane, is still offered | `test_fm_edit_e2e.EditorEndToEnd.test_orphaned_journals_recover_discard_changed_damaged`, `test_fm_persist_server.HandOver.test_kill_9_keeps_fm_panes_shell_and_recovers_the_editor`, `test_fm_persist_server.HandOver.test_a_journal_of_another_lineage_is_still_offered` |
| Saving goes through the FS_WRITE functions (temporary file 0600 next to the target, `fsync`, changed-since-open check, rename, directory `fsync`); a file changed on disk under the editor is not overwritten unless the user says so | `test_fm_edit_e2e.EditorEndToEnd.test_save_with_and_without_a_change_on_disk` |
| Opening reads regular files only (`O_PATH` + `fstat`, then that inode): a FIFO or device is never opened by the replica | `edit_server.open_original` (as FS_READ, `test_fs_edge.FifosAndDevices`) |
| The server imports no UI module for the replica (`console_ui.bytesource` and `editbuf` only) | `test_edit_journal.Source.test_server_side_modules_import_no_ui`, `test_fm_edit_e2e.EditorEndToEnd.test_kill_9_of_the_client_then_reattach_elsewhere` (`stats` `ui_modules` of the running server) |
| File contents are data: the editor draws control characters and invalid bytes as the viewer does; file names in titles and prompts go through `fm_model.display_name`, and a name with control characters is never put into an input line | `tests/test_conui_widgets_edit.py` (console_ui), `client_edit.EditorCtl.save_as` |

## Persistence and restore

| Rule | Test |
|---|---|
| File-manager snapshots are 0600 in the 0700 `<state dir>/fm` and `<state dir>/fm/<server>`, written through a temporary file (`paths.open_private`: `O_CREAT \| O_EXCL \| O_NOFOLLOW`), `fsync`, rename, directory `fsync`; no temporary file is left | `test_fm_persist_server.Snapshots.test_written_privately_once_and_idle`, `test_fm_persist_pure.Format.test_atomic_write_is_private_and_leaves_no_temp`, `test_fm_persist_pure.Format.test_fm_dir_is_0700_at_both_levels` |
| A snapshot is read only when it is a regular file of the user that nobody else may write (`O_NOFOLLOW`, `O_NONBLOCK`: a link or a FIFO planted there is refused, never followed or waited on), at most 8 MiB, JSON of a known version, of this server, every model accepted by `fm_model.check_model` (absolute paths, known fields, bounded names and selections) and not newer than the code; otherwise it is set aside as `.damaged` and nothing of it is applied (checked whole before any pane changes), the panes get defaults and the user a toast | `test_fm_persist_pure.Format.test_refused_damaged_foreign_too_new`, `test_fm_persist_pure.Format.test_refused_unless_a_regular_file_of_ours_alone`, `test_fm_persist_server.Snapshots.test_damaged_foreign_and_too_new_snapshots_give_defaults_and_a_toast` |
| A snapshot holds no file contents (unsaved editor text stays in the 0600 swap journal) and is bounded (a side's selection of more than 50 000 names, or every selection when the file would pass 8 MiB, is left out with a note) | `test_fm_persist_pure.Format.test_huge_selection_is_not_stored_and_noted`, `test_fm_persist_pure.Format.test_file_cap_drops_every_selection` |
| Resuming after a restart changes nothing a job does: the server only sends `control resume` for an `interrupted` job whose journal header (written when the job started) says persistent; the journal's header is the job (sources, resolved targets, options), so neither the server nor a snapshot can move a target. The `persistent` default comes from `jobs.json` only when it is the user's own and nobody else may write it (else ignored, logged); a non-bool option is refused | `test_jobs_restore.Reboot.test_kill_every_process_during_a_300_mb_copy_then_start`, `test_jobs_restore.AtStart.test_persistent_default_from_the_config_file`, `test_fm_persist_pure.JobsPieces.test_default_from_the_config_file` |
| `upgrade` keeps the server's connection to the job host: its fd is made inheritable together with the PTY host's fds for the one `execve`, passed as `--jobs-fd`, and cleared by the new server first thing (`server.adopt`); no pane is forked by the server, so none can inherit it; after the upgrade no fd of the server above 2 is inheritable | `test_jobs_handover.HandOver.test_upgrade_during_a_200_mb_copy` (`leaky` of the server after the upgrade, with the job host linked), `test_upgrade.Upgrade.test_upgrade_keeps_panes_clients_screens_and_history` (a pane started afterwards holds its terminal only) |
| The jobs summary (`<state dir>/notices/<server>.jobs.json`) is written 0600 in a 0700 directory through a temporary file and a rename, read only when it is a regular file of the user nobody else may write (else removed); it holds job names, no file contents | `jobs_restore.JobsRestore._load` / `_save`, `test_jobs_restore.Reboot.test_kill_every_process_during_a_300_mb_copy_then_start` (removed once shown) |

## Remote attach over ssh

`conmux attach --ssh [user@]host` makes the client run locally and `ssh host conmux proxy` carry the protocol. What that does and does not change:

- **conmux opens no network port and adds no authentication of its own.** sshd keeps port 22 and every decision about who may log in (keys, passwords, `AllowUsers`, certificates, 2FA); who can reach the multiplexer is who can log in as that user. There is no conmux password, token, key or listener to configure, leak or forget to close.
- **The proxy runs as the logged-in user** and connects to the server's Unix socket like any other client of that uid, so the server's `SO_PEERCRED` check (peer uid = server uid, before a byte is read) holds unchanged: a proxy cannot attach to another user's server, and `ssh other@host conmux proxy` reaches `other`'s server only because sshd let you in as `other`. The proxy never opens a path it was not given by the runtime directory rule (`paths.socket_path`: 0700, owned by the caller, not a symbolic link).
- **Nothing in the proxy interprets bytes**: it does not parse frames, so a hostile peer cannot reach a decoder through it; frame length and type checks stay in the server's `Reader` and the client's `Reader`.
- **The command line sent to the remote shell** is `conmux proxy -L NAME`: fixed words plus a server name that is checked against `[A-Za-z0-9_.-]{1,64}` and shell-quoted anyway. The host goes to ssh as one argv element after `--`; a host that does not match `[user@]name` (letters, digits, `. _ - : %`) or starts with `-` is refused, so it cannot become an ssh option. Extra ssh options (after `--`) must be options (a bare word would become a second host and turn ours into a command) and `-t -N -f -n -s -W -O -V -G -Q` are refused. `CONMUX_REMOTE` (the remote program) takes words of `[A-Za-z0-9_./+~=:-]` only. No local shell is started: the ssh child gets an argv list.
- **Noise before the protocol** (a remote `.bashrc` that prints) is detected on the first bytes and reported with control characters made visible; it is never parsed and never reaches the terminal raw. ssh's own standard error is passed to the terminal before WELCOME with control characters made visible, and only collected afterwards.
- **The remote pane's output is as hostile as ever** (see the threat model): the client draws cells, the server's reply rules and OSC 52 policy are the remote server's. A spawn command does not carry the local working directory or the local `DISPLAY` / `SSH_AUTH_SOCK` / `SSH_CONNECTION` to the remote server (they mean something else there, and an agent socket path would point at a different socket).
- **Host keys** are ssh's business: `StrictHostKeyChecking` and `known_hosts` apply as for any `ssh`, and their prompts reach the terminal before the client UI starts. conmux never answers them and passes no `-o` that weakens them (`ServerAliveInterval` and `ServerAliveCountMax` only).

| Line | Test |
|---|---|
| The proxy is one more client of the same uid: the server refuses a peer of another uid before reading, and the proxy passes the refusal on and ends | `test_proxy.TestSameUid.test_a_server_of_another_uid_refuses_the_proxy` |
| The proxy copies bytes in both directions unchanged (a 16 MiB frame split at odd boundaries), ends with both EOFs after delivering what it holds, starts no server without `--start`, keeps standard output for protocol bytes, loads no UI module, uses no CPU idle | `test_proxy.TestCopy`, `test_proxy.TestEnds`, `test_proxy.TestStdout` |
| A session or server name that needs quoting, a host that starts with `-` or holds shell characters, an option that is not an option: refused before ssh starts | `test_ssh_attach.TestRefusals` |
| Noise before the protocol is reported, not parsed; a version mismatch names both versions | `test_ssh_attach.TestHandshake.test_noise_before_the_protocol_is_reported_not_parsed`, `test_ssh_attach.TestHandshake.test_version_mismatch_names_both_versions_server_newer` |
| A client that sends HELLO and closes at once leaves no ghost in the session (the server once attached a client its WELCOME write had already dropped) | `test_ssh_attach.TestHelloAndGo.test_no_ghost_client_after_hello_and_close` |

## Remote panel

The connection to another host is made by the client through the code of `attach --ssh`; conmux opens no port, adds no authentication, and the other side's rights are the remote user's own (the proxy runs as that user, so the server's `SO_PEERCRED` check holds there unchanged). What a host can send is data: names, sizes, contents, links.

| Rule | Test |
|---|---|
| The host string, the server name and the ssh options of a remote panel go through the validation of remote attach (never a shell; the host follows `--` as one argument; a host that starts with `-` or holds shell characters, a server name with `/` or `;`, `-t` and friends are refused before ssh starts, in the model as well as in the form) | `test_remote_unit.Ssh.test_nothing_that_looks_like_an_option_becomes_a_host_or_a_server`, `test_remote_unit.Model.test_remote_spec_accepts_a_plain_host_and_refuses_what_ssh_could_misread`, `test_remote_server.RemoteField.test_a_remote_side_is_stored_and_broadcast_and_bad_hosts_are_refused`, `test_remote_panel.Connect.test_a_host_that_ssh_could_take_for_an_option_is_never_run` |
| A HELLO of mode `files` attaches to nothing and can use only the file-system and job messages; anything else closes it with `E_DENIED`; a read-only one cannot write | `test_remote_server.FilesMode.test_anything_beyond_files_and_jobs_closes_the_connection`, `test_remote_server.FilesMode.test_a_read_only_files_connection_cannot_write` |
| A remote name is data: a name from a remote listing becomes a path component only when it is one (not empty, at most 255 bytes, no `/`, no NUL, not `.` or `..`); `../x`, `/abs`, `a/b`, `.`, `..`, a name of 65 535 bytes are reported and skipped; control characters in a name are written as bytes and shown made visible; nothing is written outside the target | `test_remote_unit.Names.test_a_name_is_one_component_or_it_is_not_used`, `test_remote_xfer.Hostile.test_a_hostile_listing_writes_nothing_outside_the_target` |
| A symbolic link of a remote tree is created as a link only when its target is relative and stays inside the item being copied (the test of the archive extract); one that leaves the tree is copied as the file it points to; a link to a folder or to nothing is skipped; a target that is a symbolic link is never written through | `test_remote_unit.Names.test_a_link_is_made_only_when_it_stays_inside_the_item`, `test_remote_xfer.Copy.test_copy_a_tree_remote_to_local`, `test_remote_xfer.Hostile.test_a_hostile_listing_writes_nothing_outside_the_target` |
| A host that lies about sizes (a read shorter than asked, a size that changes) fails that file, aborts its temporary file and leaves nothing behind | `test_remote_xfer.Hostile.test_a_host_that_lies_about_sizes_is_reported_and_leaves_no_partial_file` |
| A host that offers no `CAP_FS`, or an older conmux that does not know the files mode, or a protocol version mismatch, gives a message that names the host and what to update | `test_remote_xfer.Hostile.test_a_host_without_a_file_system_service_is_refused_with_a_message`, `test_remote_panel.Connect.test_an_older_conmux_that_does_not_know_the_files_mode_is_named`, `test_remote_panel.Connect.test_a_protocol_version_mismatch_names_both_versions` |
| A remote panel is held by one client: the server clears `by` when it goes, and another client connects only when asked (no ssh prompt appears unasked on a second terminal); the server never opens a connection to a host | `test_remote_server.RemoteField.test_by_is_cleared_when_the_client_that_holds_the_link_goes`, `test_remote_panel.Browse.test_a_second_client_sees_not_connected_here_and_may_connect`, `test_remote_unit.FromTheModel.test_held_by_another_client_shows_not_connected_here_and_opens_no_ssh` |
| The companion shell never gets a `cd` to a path of another host; layouts record `/` for a remote side | `test_remote_server.ShellStaysHome`, `test_remote_unit.LayoutsAndHandover` |
| Snapshots and the hosts file hold host, server and path and no credential (ssh keeps its own); `hosts.json` is 0600 and read like the hotlist; a host that `attach --ssh` would refuse in it is dropped | `test_remote_server.RemoteField.test_a_snapshot_keeps_the_host_and_path_and_no_credentials`, `test_remote_unit.Hosts`, `test_remote_panel.Connect.test_the_host_goes_to_the_hosts_file_without_a_password_or_a_key` |
| The transfer journal is 0600 in the 0700 state dir, locked while its job lives, read like the F2 journals; a client that dies leaves it unfinished and the next client offers the job as interrupted, never runs it by itself | `test_remote_xfer.Interrupted.test_the_client_is_killed_and_a_new_client_offers_the_transfer` |
| Commands that would run on this machine's job host with a path of another host (find, sizes, checksums, compare, link, info, user menu, name to the command line, archives, recover) are refused on a remote panel with a message | `test_remote_unit.FromTheModel.test_commands_that_would_run_on_this_machine_are_refused_on_a_placeholder` |

## Known open issues

Found by a review on 2026-12-13, not fixed yet. Until they are, use the
workaround given with each.

- **Companion shell, fish.** The file manager types `cd` and file names into
  the companion shell. For fish it quotes them with single quotes, and fish
  reads a backslash inside single quotes as an escape. A directory whose
  name ends in a backslash leaves the quote open, and the name of the next
  directory entered is then read as commands. Workaround: with fish as the
  shell, keep the companion shell closed in directory trees you did not
  create (unpacked archives, shared folders, remote copies), or run the
  companion shell as bash.
- **Other shells.** Every shell that is not fish is quoted as a POSIX shell.
  tcsh, nushell, xonsh and PowerShell have other rules; the same care
  applies.
- **Remote attach.** A server reached with `attach --ssh` can make the local
  client start `ssh` to a host that server names, without a question, when
  it puts a remote panel into the file-manager state. The host name is
  checked and no option can be injected, but the connection uses your ssh
  configuration, keys and agent, and its prompts appear on your terminal.
  Workaround: attach over ssh only to servers you trust as much as your own
  account.
- **Remote attach, error text.** The text of a server's `ERROR` message is
  printed to the local terminal as it is, control characters included.
- **7z and rar.** These formats are extracted by the external tool into a
  private folder and checked afterwards. The size, count and ratio limits
  therefore do not stop the tool while it runs: a hostile archive can fill
  the file system. With an old 7z (before 25.01) an archive can also write
  outside the target through a link it contains. Workaround: keep 7z
  current; do not extract 7z or rar files from an untrusted source. zip and
  tar are extracted by conmux itself and are not affected.
- **Remote copy, modes.** A file copied from a remote host keeps the mode the
  remote listing gives, setuid, setgid and world-writable bits included, and
  the umask is not applied.

## Where it is enforced

- `paths._secure_dir` (runtime and state dirs), `paths.open_private` (private files), `server` (locks, socket removal by inode, daemon log).
- `core.Server._accept` (peer check), `proto.Reader` (length and type checks from the header), `core.Server._readable` (a protocol error closes that connection), `core.Server.run_command` / `_dispatch` (read-only rules), `core.Server.pane_clipboard` (OSC 52 policy).
- `console_ui/vt.py`, `vt_parser.py` (limits, replies, OSC 52 read), `console_ui/keyenc.py` `encode_paste`.
- `conmux/links.py` (OSC 8 targets).
- `conmux/proxy.py` (the remote half: bytes only, standard output reserved), `conmux/sshlink.py` (`valid_host`, `valid_options`, `remote_command`, `ssh_argv`; noise detection in `SshConnection.handshake`).
- `conmux/fs.py` `FsService.on_message` (`CAP_FS`, read-only writes, per-client limits), `read_range` (regular files only), `write_begin` / `write_commit` (temporary file, changed-since-read check, rename); `proto.decode_fs_*` (path rules).
- `conmux/jobops_archive.py` `DirTree` (component-wise resolution, `O_NOFOLLOW`), `Extract.member` / `write` / `data` / `hardlink` (normalisation, types, modes, limits, CRC), `ToolExtract` (tool output checked like members), `ZipRewrite` (never in place, unchanged-zip check), `parse_spec` (formats offered, targets).
- `conmux/archives.py` `open_file` (regular files only), `Index.add` (normalisation, `..`, bounds), `build_tar` / `zip_entries` (read and ratio caps, overlap checks), `CodecStream` (bounded decoding), `cache_load` / `Index.loads` (the cache checks); `proto.decode_fs_arc` (chain rules).
- `conmux/layouts.py` (`load_file`, `save_file`, `parse`), `conmux/layoutcmd.py` (the commands), `conmux/resurrect.py` (the saved file: `read_file`, `write_atomic`, `Resurrect`), `conmux/sync.py` (the group and the fan-out of input), `conmux/shellint.py` and `conmux/shellcmd.py` (marks, snippets, queries), `conmux/monitors.py` (monitors, triggers, the file, the rate limits).
- `conmux/ptyhost.py` (the host: fd hygiene after the fork, spawning, reaping), `conmux/ptylink.py` (the server's side).
- `conmux/jobhost.py` `Host.parse_spec` (chown rights, paths, `/` refused), `main` (privileges), `Walk` (`O_NOFOLLOW`, inode check, mount points), `Host._remove_source` and `Host.batch_done` (verified before a source goes), `Host._accept` (peer uid); `conmux/jobs.py` `JobService.on_message` (`CAP_JOBS`, read-only rules).
- `conmux/edit_server.py` `EditService.on_ops` (writer only, the unsaved-bytes cap, apply with checks, rebuild on failure), `open_original`, `_scan` / `_recover` (unlocked journals only, `O_NOFOLLOW`, the changed check), `_prepare` / `_pane_edits` (the recovery without a question: trusted lineage, the pane that showed the file, unchanged file); `conmux/edit_journal.py` `split_records` / `record_info` / `check_record`, `read_journal` (cut at the last whole frame); `proto.decode_edit*`.
- `conmux/core.py` `_dispatch` (`FILES_MODE_TYPES`), `conmux/fm_model.py` `remote_spec`, `conmux/fm_server.py` (`_active_path`, `client_gone`), `conmux/client_remote.py` (`RemoteHost.connect`, the placeholder, `job_once`), `conmux/client_xfer.py` (`safe_name`, `link_ok`, `_FileTask`, `XferJob`, the journal).
- `conmux/fm_persist.py` `read_snapshot` / `check_snapshot` (what a snapshot must be), `write_atomic`, `fm_dir`, `FmPersist._read` (set aside, notice).

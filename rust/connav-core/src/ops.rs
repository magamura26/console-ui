//! The file operations a job runs (`jobs.rs` has the queue).
//!
//! Kinds, their sources and destination, and what they give:
//!
//! ```text
//! copy      sources into the folder `destination`
//! move      the same, and the sources go
//! delete    sources, to the trash (option `trash`, on by default) or for good
//! mkdir     each source is a folder to make, with the folders above it
//! link      a link to each source in the folder `destination`
//! attrs     sets mode, owner, times, inode flags (Linux) or Windows
//!           attribute bits on the sources
//! checksum  results (location, digest in hex, size) for every file; with a
//!           `destination` (a file) the lines `digest *name` go there
//!           instead; when no file was summed, no such file is written, one
//!           that is there stays, and the log has the note `nothing-summed`
//! size      a result (location, files, folders, bytes) for every source
//! parts     results (location, size, mtime_ns, form) for every leftover
//!           under the source folders; looks, never removes. The form is
//!           `part` for a part file (`local::PART_SUFFIX`), `old` for an
//!           entry that had a name and was renamed aside for the one that
//!           replaces it (`OLD_SUFFIX`), `new` for the one that should
//!           have taken the name (`NEW_SUFFIX`); see "Replacing". The size
//!           of a folder is None
//! pack      sources into a new archive, the file `destination`
//! find      results for the entries below the sources that are looked for
//!           (`find.rs` has the options and the results)
//! rename    each source gets the name `new_names` has for it, in the
//!           folder it is in (`ops/renaming.rs`)
//! verify    each source is a checksum file: are the files it names what
//!           they were (`ops/verify.rs`)
//! ```
//!
//! How a job walks a tree. Every folder a job works in is held open as a
//! `provider::Dir`, and every entry is named relative to the open folder:
//! the source folder is opened first and without following a link, then
//! listed, and each entry is opened, read, written, renamed or removed by
//! its name in that folder. `Provider::walk` and paths put together from
//! names are not used. So a folder that somebody replaces by a link while
//! the job runs, at the name the job is about to enter or anywhere above
//! it, leads the job nowhere: it goes on in the folders it holds, and a
//! name that became a link is refused (`not-a-directory`) or, for a
//! delete, removed as the link it now is. Nothing outside the trees the
//! user named is read, written or removed, and a copy writes only inside
//! the destination folder that was opened at the start.
//!
//! Links. A copy and a move take a link as a link: a symbolic link is made
//! again with the same text, a junction as a junction to the same folder.
//! With the option `follow_links` a copy copies what the link points to
//! instead (links in a circle end with `loop`). The option is for a copy
//! (and a search, which has rules of its own): a job of another kind that names it is refused
//! when it is submitted (`invalid-argument`), and a move never follows a
//! link, because it would take what the link points to away from where it
//! is. A delete, a folder size and a leftover search never follow a link.
//! `attrs` has an option of its own, `follow`: for a source that is a link
//! the entry the link points to gets the attributes, and that is all it
//! does; below a source, and with `recursive`, only a folder that is no
//! link is entered. Without `follow` a link gets its own owner and times;
//! a mode and inode flags, which a link does not have, are not set on it,
//! and that is no error. A checksum reads what a source the user named points
//! to, when that source is a link, and follows no link below it. Pipes,
//! sockets and devices are not copied: they are left out with the log line
//! `special-file`.
//!
//! A link on Windows is one to a file or one to a folder. A copy makes the
//! kind the source link is and does not look at the target. For a new link
//! the option `link_folder` says the kind; without it the job looks at the
//! target, but not when that is on a server or a device the text alone
//! names (`Dir::link_leads_to_folder`): then the link is made as one to a
//! file, with the log line `file-link`. With `follow_links` a copy does not
//! follow a link to such a place (a server, a device, a network drive, a
//! network mount; `local/follow.rs`): it takes the link as a link, as it
//! would without the option, and the log has the line `network-link` (a
//! note). A move never follows a link, and removes the source link as it
//! does any link it copied.
//!
//! Links that lead away, and the option `away`. A job goes through a link
//! that leads away from this machine only when the option `away` has that
//! link with the text it has at that moment (`allow.rs`): pairs of the
//! link's location and its text. The pairs count on the way to the folder
//! of each source, to the destination, to the file an archive is in and to
//! a checksum file, and below that for what the job follows by itself (with
//! `follow_links`, with `follow` of `attrs`, a checksum of a link, a name in
//! a checksum file). Without its pair such a link on the way to a source
//! leaves the source out, with one line `network-link` that names the link
//! and its text and without a question, whatever `errors` says; on the way
//! to the destination the job fails with the error `network-link` before
//! anything is written. A copy with `follow_links` that meets such a link
//! below a source copies the link as a link, and what it leads to is left
//! out: the same line, and `skipped` counts it. A pack that got nothing into
//! the archive because of such links fails with the error of the first, and
//! there is no archive then (one that had the name is as it was). Nothing is
//! asked of the place the link leads to. A source or a destination that is
//! on a server by its own path is no link and needs no pair. "Away" is seen
//! from the folder the link is in (`local/follow.rs`): from a server the way
//! back to this machine needs its pair as well. The target of a new link may
//! be behind a link that leads away: nothing is opened there, the text is
//! written as it was given (the note `file-link`).
//!
//! Mounts of another machine below a source (Unix). The user named the tree,
//! so a job goes into a mount it meets in it as into any folder: a copy, a
//! move, a delete, a folder size, a checksum, `attrs`, a pack, a search for
//! leftovers. That holds for a source that is spelled without a link. When a
//! link was passed on the way to the source, or below it (`follow_links`),
//! what the user named is that link and not where the mount is: a mount of
//! another machine behind it is entered with the pair of that link only, and
//! is left out like the target of a link otherwise. The same goes for a file
//! that is mounted there. The question is asked of the folder that is held
//! open, by the path the system has for it (`local/follow_unix.rs`), so it
//! has the same answer for every spelling. A search (`find.rs`) enters no
//! such mount below a source, however the source is spelled. On Windows a
//! volume that is mounted in a folder is a link.
//!
//! Depth. A job enters `MAX_DEPTH` folders below a source and no more. A
//! folder beyond that is not entered: the log names it with the code
//! `limit`, the job counts an error, and the folder stays where it is with
//! everything in it. A move and a delete then leave every folder above it
//! as well (a folder goes only when everything in it was handled).
//!
//! Folders that are not on the disk. A recursive delete enters every
//! folder that is no link, also a placeholder folder of a cloud provider
//! (a folder whose content is fetched when it is listed). That was not
//! tested on a cloud folder. A file with the read-only bit of Windows is
//! deleted without a question of its own.
//!
//! The attributes a copy gives an entry are those of the file or folder
//! that was opened and read (`Reader::stat`, `Dir::own_stat`), not those the
//! listing showed: a name that was swapped in between gives the bytes and
//! the rights of one and the same file.
//!
//! What a copy keeps: the modification and access time and, where the two
//! sides have them, the permission bits or the Windows bits read-only,
//! hidden, system and archive; the owner only with `keep_owner`. The
//! creation time is not kept. A file is written to its part file and
//! renamed when it is complete (`local.rs`); nothing is synced to the
//! medium unless `sync`.
//!
//! The part file is the writer's own: it never removes and never writes
//! over an entry it did not create. A file, a folder or a link that has
//! the name `<name>.connav-part` already (what a copy left that did not
//! finish, or a file of the user's that is called so) stays as it is, and
//! the writer takes a name of the random form (`local.rs`). So a source
//! whose own name ends in `.connav-part` is a file like any other.
//!
//! The source's mode, owner and attribute bits go only onto entries the
//! job made or replaced as a whole. A file that is overwritten is a new
//! file under the old name and gets the source's (as `cp -p` does). A file
//! that is appended to keeps its own mode, owner and bits, and its time is
//! that of the write; a resumed copy, which completes the file, takes the
//! source's times. A folder that was there and is merged into keeps
//! everything of its own. A folder the job makes is its owner's alone
//! (mode 0700) while it is filled and gets the source's mode, or with
//! `keep_mode` off the mode a new folder gets, when its content is in; a
//! job that is stopped leaves it private. Set-user-id, set-group-id and
//! sticky are never kept unless `keep_setid`, and then only when the new
//! entry belongs to the source's owner: set-user-id and sticky when the
//! owner is kept (`keep_owner`) or is the user the engine runs as,
//! set-group-id only with `keep_owner`. `keep_owner` counts here only where
//! both sides have owners, so that the owner is really set. A move across
//! volumes is a copy and follows the same rules; a move that is a rename
//! changes nothing.
//!
//! The job `attrs`. When it changes the owner or the group of a file, the
//! system takes set-user-id and set-group-id away from it (set-group-id not
//! always). The job takes no more than that away, and puts back what is gone
//! only where `mode` names the whole mode or `mode_set` the bit. When an entry
//! has fewer of the two bits in the end than the change asked for, the log
//! has the note `setid-cleared` with them (the system also leaves
//! set-group-id out, without an error, for a group the user is not in). Inode
//! flags that nobody can change where the entry lies (`inode.rs`) are not
//! asked for: they give one error `unsupported` with their letters, and the
//! other changes of the entry are made; flags that only a folder can have
//! give a file the note `unsupported`. With `recursive` a folder gets its
//! times, and the flags `i` and `a`, when everything in it is done: to read
//! its content changes the time of the last access.
//!
//! Append and resume write only into the file the user was asked about:
//! the name is opened without following a link, and what is opened must be
//! the file that was looked at (device and inode, volume and file id) with
//! the length it had (`WriteOptions::expect`). A link put at the name
//! since, another file or another length is `changed`: nothing is written,
//! the job looks again and asks again (three times at the most for one
//! file, then it is an error like any other). A destination that is a hard
//! link of some other file is appended to: it is the file the user saw.
//!
//! A move is a rename where the system can do that. Where it cannot
//! (another volume, another provider) each file is copied, and its source
//! is removed only after the copy is committed and the size of the new
//! file is the number of bytes that were read. A commit that fails, and a
//! file that was skipped at a read error, leave the source. A folder is
//! removed when everything in it was moved.
//!
//! What such a move removes is the entry it read, not whatever has the
//! name by then (`Dir::remove_same`): the entry at the name must be the
//! file that was opened (device and inode, volume and file id), with the
//! size and the modification time it had when it was opened. A program
//! that saved the file meanwhile (a new file renamed over the name, or
//! bytes written into the old one) keeps its version: the source stays,
//! the log has the line `changed`, the job counts an error, and the copy
//! that was made stays at the destination. On Windows the comparison and
//! the removal use one handle. On Unix they are two calls (`fstatat`,
//! `unlinkat`), and a save by rename that falls between the two is lost;
//! the file is held open until then, so that its inode number is given to
//! no other file. A link is compared with what it was just before its text
//! was read. Where nothing says what an entry is (no identity in
//! `Reader::stat` or `Dir::stat`), the size and the time decide. On a server
//! they are those of a look right before the file is opened, since not each
//! server tells a time as exactly in a listing as of one entry; there the
//! comparison and the removal are two calls, and an entry of which the server
//! tells neither a size nor a time is removed by its name. A file whose size at
//! that look, or whose time where a listing tells it as exactly, is not what the
//! listing said is `changed` and is not read; "retry" takes it as it is by then.
//!
//! Replacing. Nothing at the destination goes before what replaces it is
//! there, complete:
//!
//! * a file over a file or a link: the new file is written to its part
//!   file and renamed over the name (`local.rs`); a move inside a volume
//!   is one rename that replaces;
//! * a link over a file or a link: the text of the source link is read,
//!   the link is made under a name of its own beside the destination
//!   (`<start of name>~<16 hex>.connav-new`, a name that must be free) and
//!   then takes the name; a move inside a volume brings the link itself
//!   over under that name first;
//! * a folder over a file or a link: the new folder is made under such a
//!   name and then takes the name.
//!
//! "Takes the name" is one rename where the system renames the one over
//! the other. Where it does not (Windows renames nothing over a folder,
//! and a link to a folder is a folder there; no system renames a folder
//! over a file), what had the name is renamed aside to `<start of
//! name>~<16 hex>.connav-old`, the new entry is renamed in, and then the
//! old one is removed. When the second rename fails, the old entry gets
//! its name back. If a step of that fails too, the log names the entry
//! that is left under its other name; nothing is lost. When the new entry
//! cannot be made at all (the link text cannot be read, links cannot be
//! made there, the folder cannot be made), the destination is as it was.
//!
//! Which of the two ways it is follows from what the two entries are, and
//! from nothing else. An error of the one rename (the old file is
//! read-only on Windows, somebody has it open, no right) is an error like
//! any other, with its question; the old entry is not taken away the long
//! way round instead. The long way does not take a read-only entry of
//! Windows away either (`permission`): a link or a folder replaces nothing
//! that a file would not replace. What has the name is looked at again
//! right before: a real folder that took it since the question is
//! `folder-in-the-way` and is neither renamed nor removed, and a name that
//! became free is just taken. The search for leftovers (`parts`) names the
//! entries that a replace which was killed half way left under the two
//! other names.
//!
//! Over the file that was looked at. A copy of one file with the option
//! `replaces` writes over what has the name only when that is still what the
//! caller looked at: a list of volume and file id, size, time, for a link its
//! text and the change time (`provider::Target`; all but the text as
//! `Engine::stat` without `follow` gives them, None where the place keeps no
//! such thing; the change time may be None or be left out by a caller that does
//! not know it, and does not count then). There is no
//! question `exists` then, whatever the option `exists` says. When something
//! else has the name, or nothing, the file fails with the error `changed` like
//! at any other error (`errors`), nothing is written and the part file goes. On
//! this machine the comparison and the replacing are one step (`local.rs`,
//! "Writing"); in an archive the member is compared before it is written, and
//! the archive is left as it is when it was changed itself. (On Linux a file
//! that is written in the moment after that comparison, or by a program that has
//! it open, is replaced all the same.) The option is for a copy of one source, a
//! file: anything else is `invalid-argument`.
//!
//! An empty list says that nothing had the name (`Options::free`): the file gets
//! it only while it is free. When something has it by then, whenever that came,
//! the file fails with the error `exists` in the same way, without a question.
//!
//! With the option `rights` beside it, the new file has the rights of the one
//! it replaces before it has its name, in place of the source's mode and owner
//! (`local.rs`, "Rights"). `keep`: all of them, or the file fails with the error
//! `rights-not-kept` and nothing is replaced; its detail says what could not be
//! kept. `owner-only`: all of them, or the new file is for its owner alone, and
//! a note with the code `owner-only` has that detail. An archive keeps no such
//! rights: `rights-not-kept`. (On Windows the old file's rights can be changed
//! at the very end, when the new file has the name: what then cannot be put on
//! it is such a note with both words, or the error `rights-not-kept` in the log
//! of a file that is done, whose detail begins with "the new file has the name".)
//! Where nothing had the name there are no rights to keep (`keep` is
//! `invalid-argument`), and `owner-only` makes the new file one for its owner
//! alone, without a note; where that is not certain, the file fails with
//! `rights-not-kept` and has not got its name.
//!
//! A real folder, empty or not, where a file or a link should go is never
//! removed and never written over: the conflict has the code
//! `folder-in-the-way`, "skip" and "rename" do what they say, and every
//! other answer or option leaves the entry out with that log line. On
//! Windows a file does not take the place of a link to a folder either:
//! the system refuses the rename (`is-a-directory`) and nothing changes.
//!
//! Twins. Two sources of one job can get the same name in one destination
//! folder: `A.txt` and `a.txt` from a folder that tells them apart into
//! one that does not, two sources of one name, two folders that merge. A
//! job remembers, for every destination folder while it fills it, what it
//! wrote there: what each entry is (device and inode, volume and file id)
//! or, where the provider cannot say that, its name without case. When
//! the destination name is taken by such an entry, the conflict has the
//! code `twin`. It is asked each time: an answer "for all" is not used
//! for it and not kept from it. With an option in place of a caller
//! (`overwrite`, `newer`, `append`, `resume`) the second source is left
//! out with the log line `twin` and never written over the first; a move
//! keeps that source. `skip` and `rename` do what they say. The memory is
//! one set for each level of the tree the job is in, of the entries it
//! made in that folder.
//!
//! The same file twice. Whether source and destination are one file is
//! told by what they are (device and inode, volume serial and file id),
//! never by their paths:
//!
//! * the same entry (a copy or a move onto itself, also by another path to
//!   the same folder): left out, log line `same-file`. So is an entry of a
//!   volume that has no numbers for its entries, onto another one there: it
//!   can be the same one (a share that is come to by two names), and a move
//!   that copied it onto itself would remove the only one;
//! * the same entry by two ways that nothing tells apart (two sessions of one
//!   server, a session of this machine beside its own folder): before a move
//!   gives a file its name or replaces a link, what is to have the name, which
//!   has one of its own until then, is looked for in the source folder. When it
//!   is there the two folders are one, and the entry is left out (`same-file`).
//!   So it is when the name is to be replaced and the destination itself does
//!   not show the new one. A name that was free is asked for too: a mount of
//!   the server on this machine, by a program that keeps listings, can miss a
//!   file that is there. A folder that is merged with one that is there and a
//!   file that is added to have no such thing: a small file is made for the
//!   look, and goes again. Where none can be made, nothing is added to a file as
//!   long as the source, and the merged source folder stays when its entries are
//!   moved;
//! * a move from a folder of this machine to a server: the folder can be such a
//!   mount, and that it does not show the new file says nothing (`hearsay`). So
//!   a target with the size and the time of the source (`alike`), or a link with
//!   its text, is not replaced, and nothing is added to one as long as it
//!   (`same-file`). What stays unseen: a source that was changed or taken away
//!   on the server since the mount listed it, a mount that sends what is written
//!   only later, one that shows no true time of a file (when it was mounted, or
//!   now), two mounts of one server, an empty folder onto itself;
//! * the same entry under another spelling of its name, in a folder that
//!   takes the two for one name (blind to case, as on Windows and in a
//!   folder of Windows seen from Linux, or to the form of a letter): a
//!   move renames it, a file, a folder or a link, and a copy leaves it out;
//! * two names of one file (hard links): a copy leaves it out (the bytes
//!   are there); a move removes the source name. In one folder the two
//!   cases look alike, one file under two names: the file has two names
//!   there only when the folder's own list has both, each as it is
//!   written. Else it is one entry, and it is renamed and never removed;
//! * a folder into itself or into a folder below it: refused, log line
//!   `into-itself`, before anything is made.
//!
//! Three things a new entry may not get as the source has them:
//!
//! * the mark of the web (Windows): a file that is copied, or moved to
//!   another volume, or unpacked from an archive that has it, gets the same
//!   one (`provider::Zone`), but on a file system that has no place for it.
//!   A mark that is there and cannot be read, or is too long, is carried as
//!   a short one. A new file that should have one and cannot get it stays,
//!   with the log line `no-mark`, and counts as an error. Other streams of
//!   a file are not copied;
//! * a time the system does not take (a year before 1601 on Windows, one an
//!   archive made up): the file keeps the time it was written, log line
//!   `attrs`;
//! * a name out of an archive that is no text, on Windows
//!   (`Dir::fit_name`): U+FFFD stands where a byte was. Two names that come
//!   out alike are a `twin`. A name from a folder of this machine is kept
//!   as it is, also with half a character in it: Windows has such names.
//!
//! Archives (`archive.rs`). An archive is a folder here: a copy out of one,
//! into one, a delete, a move and the others work on its locations as on
//! every other. What is different:
//!
//! * a zip is written anew as a whole, once, at the end of the job
//!   (`provider::Batch`): the counters go on for the members that are
//!   copied over, and until the last step the old archive is as it was. A
//!   job that is cancelled or fails before that changes nothing in the
//!   archive. A move into an archive removes its sources only after that
//!   step, each one only when it is still the file that was read; a move
//!   out of one removes the members in that step, so a job that is stopped
//!   before leaves what it copied on both sides;
//! * a source that is an archive's own folder (`zip:<file>!/`) stands for
//!   everything in it. The log then names the members that are not in the
//!   tree (`unsafe-name` and other codes of `archive`), and each counts as
//!   an error;
//! * what comes out of an archive is not trusted (`Dir::untrusted`): of a
//!   mode only `0o755` is kept, never an owner or a set-id bit, and a link
//!   is made only when its text stays inside the folder that is copied into
//!   (`archive::names::stays_inside`), else it is left out with the log
//!   line `unsafe-link` and counted as an error;
//! * before the first member is unpacked the job adds up what the members
//!   say they have. More than `max_unpacked` ends it with `limit`; more
//!   than a hundred times what they take in the archive is the question
//!   `unpack`. All sources in one archive are looked at together: bytes
//!   that several hard links share are written once for each of them and
//!   are in the archive once, and with `follow_links` a folder is written
//!   once for every path that leads to it. The bytes that come are counted
//!   against the same limit;
//! * the archive that is written, and its part file, are left out when they
//!   are among the sources (`into-itself`): by what they are, and by their
//!   folder and their names, which count also where the volume does not say
//!   whether it is that folder.
//!
//! `pack` makes a new archive of the sources, in the form the option
//! `format` names or else the end of the name says. A folder that has the
//! name, or a file, is the question `exists`; append, resume and newer are
//! no answers to it and leave everything out.
//!
//! Servers (`sftp.rs`, `scpshell.rs`). What a server shows is made by whoever has the
//! server, so it is not trusted either (`Dir::untrusted`), and it is no
//! archive (`Dir::in_archive`):
//!
//! * a link that is copied from a server to this machine is made only when
//!   its text stays inside the folder that is copied into, as for an
//!   archive: else `unsafe-link`, counted as an error, and the link stays
//!   where it is. A link that goes from a server to a server, the same one
//!   or another, or into an archive, keeps its text: there it is looked at
//!   when it comes to this machine. What comes out of an archive is looked
//!   at before it is made on a server, as before it is made here;
//! * of the mode of a file or folder that comes from a server to this
//!   machine only `0o755` is kept, never a set-id bit; a copy on servers
//!   and into an archive keeps the nine bits;
//! * with `follow_links` the server follows a link, and what is copied is
//!   what the server gives under the name. A server tells of no folder
//!   which one it is, so a loop is not seen. It ends where the server
//!   follows no further (each level is one more link in the path it is
//!   asked for; Linux follows 40 in one path, and the folder is an error
//!   line), else at `MAX_DEPTH` folders (`limit`, the folder stays), and
//!   with `limit` for the whole job when it came to more entries than an
//!   archive may have (`archive::MAX_NODES`);
//! * every call goes by a path, so before an entry is removed, renamed or
//!   replaced or gets attributes by its name, and before the source of a move
//!   is read, each folder on the way to it, from below the folder the job was
//!   given, has to be a folder and no link still (`Dir::check_place`): else
//!   `changed`, and the entry stays. What is exchanged between that and the
//!   call is not noticed;
//! * the limits of what is unpacked (`max_unpacked`, the question `unpack`)
//!   are for archives alone;
//! * a folder the job makes on a server is made for its owner alone and
//!   gets its mode when it is filled, as on this machine
//!   (`Dir::mkdir_private`). A server that does not take the mode: the
//!   note `attrs` for the folder, and the job goes on. One that does not
//!   remove the folder that was made to find a mode out: a note with the
//!   code of its answer and the path of that folder, once in a session, and
//!   the folders after it stay for their owner alone (`sftp.rs`).
//!
//! Mounts of another machine in what goes away. A delete, one to the trash
//! too, and a move take a folder with everything in it, and a move that is
//! one rename carries along what is mounted in it. So a source that is a
//! folder above a mount of another machine is not touched, unless the option
//! `mounts` says so: it has one error line `mount-inside`, nothing of it is
//! removed, renamed or counted, and the job goes on with the next source
//! (with `errors` = cancel it ends there). That is no question of the job:
//! the way to go on is a job with the option. The detail of the line is made
//! to be read by a program: the first line of it begins with the number of
//! the mounts, and each line after it is the path of one, the first
//! `MOUNTS_NAMED` of them, with `?` for a control character.
//!
//! What counts is the table of mounts (`mounts.rs`) as it is right before the
//! source is touched, and the true path of the source, however it is spelled;
//! nothing is walked and no mount is asked. When the system does not tell that
//! path and there is a mount of another machine anywhere, the source is
//! refused too, with the reason `unknown`. A source that is such a mount
//! itself, or is in one, is what the user named, and no reason to refuse. A
//! mount of this machine is none either. A place where the system mounts
//! something on demand has its line in the table from the moment it is set
//! up, so it is refused before anything enters it. The other jobs do not look:
//! they read, or change what the user named (`rename` gives a folder another
//! name where it is). On Windows a volume that is mounted at a folder is a
//! link: a delete removes the link, and a move takes it along as one.
//!
//! The job then goes on for as long as it takes, and something may be mounted
//! below the source meanwhile. So in the walk of a delete and of a move an
//! entry on another device than its folder is asked which mount it is in,
//! before it is opened, and a folder once more when it is open, before
//! anything in it is listed. One of another machine, or one that is not in
//! the table, is left as it is with a line `mount-inside` of its own (for the
//! latter the reason `unknown`), and so stay the folders above it. A whole
//! folder is renamed, and put into the trash, only after the table was found
//! unchanged since the look, or was looked at again. In the moment between
//! that look and the call a mount can still be carried along by the rename;
//! nothing in it is removed by that.
//!
//! Where the table cannot be read, and on a system that has none (macOS, the
//! BSDs), such a walk stays on the device of the source: what is on another
//! one is left out with `mount-inside`, reason `unknown`, also when it is a
//! disk of this machine. A rename and the trash take a folder as a whole, so
//! there it is looked through first: when something in it is on another device,
//! or a folder in it cannot be read, the source is not touched, with
//! `mount-inside`, reason `unknown`. The entries are looked at by their
//! folders, nothing on another device is opened, and the look costs what a
//! listing of all these folders costs.
//!
//! Questions (`Job::ask`): the job posts one and waits.
//!
//! ```text
//! exists  the destination name is taken; `code` is `exists`, `twin` or
//!         `folder-in-the-way` (above). overwrite, skip, rename (with a
//!         name, or without: "name (2).ext"), append, resume (go on where
//!         the destination ends), newer, cancel. append and resume are
//!         for a file onto a file; elsewhere they leave the entry out. A
//!         folder onto a folder is no conflict: the two are merged.
//! error   a call failed; `code` is the error's. retry, skip, skip-all, cancel
//! name    the source's name cannot be a name in the destination: by the
//!         rules that are known before anything is asked
//!         (`provider::check_entry_name`), or because the destination
//!         refused it when the name was looked at or the entry was to be
//!         made (`invalid-name` about an entry of the destination folder:
//!         a name that is too long, a character the file system does not
//!         take). skip, rename (with a name), cancel. The name that is
//!         given is checked and tried like the first one
//! trash   the trash cannot take the entry; `code` is `no-trash`. delete
//!         (for good), skip, cancel
//! unpack  the members get much longer than they are in the archive; `code`
//!         is `ratio`, `src_size` what they take there and `dst_size` what
//!         they say they have. continue, cancel
//! ```
//!
//! `newer` writes over the destination only when both modification times
//! are known and the source's is the later one. Equal times, and a time
//! that is not known on either side, leave the destination as it is.
//!
//! The `trash` question is asked only when the trash cannot take the
//! entry. Anything else that goes wrong on the way to the trash (the entry
//! is gone, may not be touched, is in use, the shell failed) is an `error`
//! question: retry or skip, and never a delete for good.
//!
//! Loops. Every loop of a job looks for a cancel at its top
//! (`Job::checkpoint`) and has a bound: an entry is decided again because
//! its name was taken or freed in the very moment `DECIDE_AGAIN` times at
//! the most, and only when the error is about the destination name itself;
//! every other round is one answer "retry" of the user.
//!
//! An answer with `for_all` is kept for the rest of the job (per kind, and
//! for `error` per code; `retry` is never kept). The options `exists`,
//! `errors`, `names` and `no_trash` answer in place of a caller, for a job
//! that runs with nobody to ask. After "skip-all" to an error a name the
//! destination refuses is an error like the others, and is not asked about.
//!
//! What is left out is in the log. Every entry a job leaves out has one
//! line there: an entry that an answer or an option left out where the
//! destination name was taken (skip, a "newer" that found nothing newer,
//! append or resume where no file meets a file) has the code `skipped` and
//! the location of the source; one that a rule left out has the rule's
//! code (`same-file`, `twin`, ...), a name that cannot be one has the code
//! of the name, an entry the trash does not take that of the trash. None of
//! these lines is an error: `skipped` counts them, `errors` does not. The
//! log keeps the last `jobs::LOG_KEEP` lines of a job, whatever they say,
//! and counts all it ever wrote.
//!
//! What cancel leaves. A job stops before its next chunk or entry. The
//! file it was writing leaves nothing: the part file is removed. Files and
//! folders that were complete stay. A destination folder that the job made
//! and that is still empty is removed again, level by level; one that
//! holds a finished file stays. A move leaves every entry on exactly one
//! side, except a file whose copy was committed in the very moment: that
//! one is on both.
//!
//! Memory: the entries of one folder per level of the tree the job is in,
//! one buffer of `chunk` bytes, and what `jobs.rs` bounds. The totals come
//! from a first pass over the sources (option `count`), which lists every
//! folder once more and keeps nothing.
//!
//! The totals of a move. The first pass lists only the folders that will be
//! copied: those that go to another volume or provider, and those that are
//! merged with a folder that is there. A folder that goes by a rename is one
//! entry without bytes, and nothing in it is looked at. A source on another
//! machine (a server, a share) is not asked anything before its turn: it is one
//! entry until then, and `Counters::counting` says that the totals can still
//! grow. So it is with a folder of which nothing says whether it can be renamed.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use sha2::{Digest, Sha256};

use crate::allow::Allowed;
use crate::archive::{self, Format};
use crate::compare::{self, Side, Task, Work};
use crate::error::{Code, Error, Result};
use crate::events::Value;
use crate::find::{self, Query};
use crate::jobs::{Answer, Job, Kind, LogKind, Question, Spec};
use crate::local::{Away, LocalDir, LocalProvider, PART_SUFFIX};
use crate::location::{Location, LOCAL, SITES};
use crate::provider::{
    is_number, may_be_one, number_of, open_dir_checked, reason, Attrs, Batch, Caps, Control, Dir, Entry, Expected, LinkKind, Provider, Reader, Rights, Stat, Step, Target, WriteMode,
    WriteOptions, Writer, LINK, SPECIAL,
};
use crate::mounts::{Apart, Into, Mounts};
use crate::text::Text;
use crate::{temp, trash};

mod renaming;
pub mod syncing;
mod verify;

pub use verify::MISMATCH;

/// Folders below a source that a job enters at the most. Each level holds
/// one open folder (two for a copy).
pub const MAX_DEPTH: u32 = 200;
/// Bytes read and written at a time unless `chunk` says otherwise: the
/// most a paused or cancelled job still moves.
pub const CHUNK: usize = 1 << 20;

/// The earliest and the latest time an option may name, in nanoseconds
/// since 1970: 1601-01-01, and the last moment a FILETIME of 63 bits counts
/// (in the year 30828).
pub const MIN_TIME_NS: i128 = -11_644_473_600 * 1_000_000_000;
pub const MAX_TIME_NS: i128 = (i64::MAX as i128 - 116_444_736_000_000_000) * 100;

/// The codes this module adds to `error::Code` (as `Code::Other`).
pub const SAME_FILE: &str = "same-file";
pub const INTO_ITSELF: &str = "into-itself";
pub const SPECIAL_FILE: &str = "special-file";
/// The code of a note: a job `checksum` summed no file, so it wrote no file
/// of sums, and one that was there is as it was.
pub const NOTHING_SUMMED: &str = "nothing-summed";
pub use crate::provider::{CHANGED, NETWORK_LINK, NO_MARK, OWNER_ONLY, RIGHTS_NOT_KEPT, SETID_CLEARED};
pub const NO_TRASH: &str = "no-trash";
/// A mount of another machine is in the folder that is to go away (module
/// text, "Mounts of another machine in what goes away").
pub const MOUNT_INSIDE: &str = "mount-inside";
/// Paths of mounts the detail of `MOUNT_INSIDE` names.
pub const MOUNTS_NAMED: usize = 8;
/// The destination entry is one this job wrote itself (module text, "Twins").
pub const TWIN: &str = "twin";
/// A new link was made as one to a file, because its target was not looked
/// at (module text, "Links").
pub const FILE_LINK: &str = "file-link";
/// A folder has the name a file or a link should get.
pub const FOLDER_IN_THE_WAY: &str = "folder-in-the-way";
/// The log line of an entry that an answer left out (module text, "What is
/// left out is in the log").
pub const SKIPPED: &str = "skipped";
/// A new link stays under a name of its own: what it takes the place of is gone,
/// and it could not get the name.
pub const NOT_PLACED: &str = "not-placed";

/// A link in an archive leads outside the folder that is copied into.
pub const UNSAFE_LINK: &str = "unsafe-link";
/// The members of an archive unpack to much more than they take in it.
pub const RATIO: &str = "ratio";

/// How often one entry is decided again because the destination name was
/// taken, or was free again, between the look and the call.
const DECIDE_AGAIN: u32 = 8;
/// What the names of the entries end in that a replace makes for a moment
/// beside the destination entry: the new one before it has the name, and
/// the old one before it goes (module text, "Replacing").
pub const NEW_SUFFIX: &str = ".connav-new";
pub const OLD_SUFFIX: &str = ".connav-old";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Exists {
    Ask,
    Overwrite,
    Skip,
    Rename,
    Append,
    Resume,
    Newer,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum OnError {
    Ask,
    Skip,
    /// The job fails with the error.
    Cancel,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum OnName {
    Ask,
    Skip,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum NoTrash {
    Ask,
    Delete,
    Skip,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Algo {
    Sha256,
    Md5,
    Crc32,
}

/// What to do when an archive unpacks to much more than it is long.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum OnRatio {
    Ask,
    Continue,
    /// The job fails with `ratio`.
    Cancel,
}

/// The options of a job. `parse` reads them from pairs of a key and a
/// value; a key that is not known, or a value of the wrong kind, is
/// `invalid-argument`.
#[derive(Clone, Debug)]
pub struct Options {
    /// `exists`: ask, overwrite, skip, rename, append, resume, newer.
    pub exists: Exists,
    /// `errors`: ask, skip, cancel.
    pub errors: OnError,
    /// `names`: ask, skip.
    pub names: OnName,
    /// `no_trash`: ask, delete, skip.
    pub no_trash: NoTrash,
    /// `name`: the new name, for a job with one source (copy, move, link).
    pub name: Option<Text>,
    /// `follow_links`: copy what a link points to.
    pub follow_links: bool,
    /// `keep_times`, `keep_mode` (on), `keep_owner`, `keep_setid` (off).
    pub keep_times: bool,
    pub keep_mode: bool,
    pub keep_owner: bool,
    pub keep_setid: bool,
    /// `sync`: write each file to the medium before it gets its name.
    pub sync: bool,
    /// `count`: a first pass for the totals (on).
    pub count: bool,
    /// `trash`: a delete goes to the trash (on).
    pub trash: bool,
    /// `link`: symbolic, hard, junction.
    pub link: LinkKind,
    /// `link_folder`: a symbolic link to a folder (true) or to a file
    /// (false); without it the job finds out (module text, "Links").
    pub link_folder: Option<bool>,
    /// `text`: what a symbolic link holds (else: the source's path).
    pub text: Option<Text>,
    /// `recursive`: attrs and parts go into folders (parts: on).
    pub recursive: Option<bool>,
    /// `follow`: attrs of what a source link points to.
    pub follow: bool,
    /// `mode` (all permission bits), `mode_set`, `mode_clear`.
    pub mode: Option<u32>,
    pub mode_set: u32,
    pub mode_clear: u32,
    pub uid: Option<u32>,
    pub gid: Option<u32>,
    /// `mode_x`: of the bits 0111, set only on folders and on files that
    /// have one of them already (the `X` of chmod).
    pub mode_x: u32,
    /// `inode_set`, `inode_clear`: inode flags (`inode.rs`).
    pub inode_set: u32,
    pub inode_clear: u32,
    /// `mounts`: a delete and a move take a folder that a mount of another
    /// machine is in (module text).
    pub mounts: bool,
    /// `replaces`: a copy replaces this entry and no other (module text, "Over
    /// the file that was looked at").
    pub replaces: Option<Target>,
    /// `replaces` with an empty list: nothing had the name, and the file gets
    /// it only when that is still so.
    pub free: bool,
    /// `rights`: with `replaces`, the new file gets the rights of the old one
    /// (module text, "Over the file that was looked at").
    pub rights: Option<Rights>,
    /// Which of the three times below are the word `now` instead of a
    /// number: when the job began, one moment for all its entries.
    pub now: [bool; 3],
    /// `mtime_ns`, `atime_ns`, `ctime_ns` (when made; Windows).
    pub mtime_ns: Option<i128>,
    pub atime_ns: Option<i128>,
    pub ctime_ns: Option<i128>,
    /// `attrs_set`, `attrs_clear`: Windows attribute bits.
    pub attrs_set: u32,
    pub attrs_clear: u32,
    /// `algo`: sha256, md5, crc32.
    pub algo: Algo,
    /// `chunk`: bytes at a time, 4 KiB to 64 MiB.
    pub chunk: usize,
    /// `format`: of a new archive (`zip`, `tar`, `tar.gz`); without it the
    /// end of the file name says it.
    pub format: Option<&'static Format>,
    /// `level`: 0 (stored) to 9, for a new archive.
    pub level: u8,
    /// `ratio`: ask, continue, cancel.
    pub ratio: OnRatio,
    /// `max_unpacked`: bytes one job takes out of archives.
    pub max_unpacked: u64,
    /// `new_names`: one for each source of a rename, a list of texts.
    pub new_names: Vec<Text>,
    /// `away`: the links that lead away from this machine and may be
    /// passed, a list of pairs (location, text) (module text, "Links that
    /// lead away").
    pub away: Allowed,
    /// What a search looks for (`find.rs`).
    pub find: Query,
    /// What a job of `compare.rs` works on. No option of a caller: such a job
    /// is started by a call of its own.
    pub task: Option<Task>,
}

impl Options {
    /// What the job works on, for one of `compare.rs` that has not ended.
    pub(crate) fn work(&self) -> Option<Work> {
        self.task.as_ref().and_then(Task::work)
    }
}

impl Default for Options {
    fn default() -> Options {
        Options {
            exists: Exists::Ask,
            errors: OnError::Ask,
            names: OnName::Ask,
            no_trash: NoTrash::Ask,
            name: None,
            follow_links: false,
            keep_times: true,
            keep_mode: true,
            keep_owner: false,
            keep_setid: false,
            sync: false,
            count: true,
            trash: true,
            link: LinkKind::Symbolic,
            link_folder: None,
            text: None,
            recursive: None,
            follow: false,
            mode: None,
            mode_set: 0,
            mode_clear: 0,
            mode_x: 0,
            inode_set: 0,
            inode_clear: 0,
            mounts: false,
            replaces: None,
            free: false,
            rights: None,
            now: [false; 3],
            uid: None,
            gid: None,
            mtime_ns: None,
            atime_ns: None,
            ctime_ns: None,
            attrs_set: 0,
            attrs_clear: 0,
            algo: Algo::Sha256,
            chunk: CHUNK,
            format: None,
            level: archive::LEVEL,
            ratio: OnRatio::Ask,
            max_unpacked: archive::MAX_UNPACKED,
            new_names: Vec::new(),
            away: Allowed::none(),
            find: Query::default(),
            task: None,
        }
    }
}

impl Options {
    pub fn parse(pairs: &[(String, Value)]) -> Result<Options> {
        let mut o = Options::default();
        for (key, value) in pairs {
            let bad = || Error::new(Code::InvalidArgument).with_detail(format!("the option {key}"));
            let flag = || match value {
                Value::Bool(b) => Ok(*b),
                _ => Err(bad()),
            };
            let word = || match value {
                Value::Text(t) => t.to_str().map(str::to_string).ok_or_else(bad),
                _ => Err(bad()),
            };
            let text = || match value {
                Value::Text(t) => Ok(t.clone()),
                _ => Err(bad()),
            };
            let int = || match value {
                Value::Int(i) => Ok(*i),
                _ => Err(bad()),
            };
            let bits = || int().and_then(|i| u32::try_from(i).map_err(|_| bad()));
            let permissions = || bits().and_then(|b| if b & !0o7777 == 0 { Ok(b) } else { Err(bad()) });
            // an owner: every number but the one the system reads as "leave
            // it as it is" (chown(2): -1)
            let owner = || bits().and_then(|id| if id == u32::MAX { Err(bad()) } else { Ok(id) });
            // a time both systems can hold: from 1601 to the year 30828
            // (what a FILETIME counts; a `time_t` of 64 bits holds more)
            let time = || int().and_then(|ns| if (MIN_TIME_NS..=MAX_TIME_NS).contains(&ns) { Ok(ns) } else { Err(bad()) });
            let time_or_now = || match value {
                Value::Text(t) if t.as_bytes() == b"now" => Ok((true, None)),
                _ => time().map(|ns| (false, Some(ns))),
            };
            match key.as_str() {
                "exists" => {
                    o.exists = match word()?.as_str() {
                        "ask" => Exists::Ask,
                        "overwrite" => Exists::Overwrite,
                        "skip" => Exists::Skip,
                        "rename" => Exists::Rename,
                        "append" => Exists::Append,
                        "resume" => Exists::Resume,
                        "newer" => Exists::Newer,
                        _ => return Err(bad()),
                    }
                }
                "errors" => {
                    o.errors = match word()?.as_str() {
                        "ask" => OnError::Ask,
                        "skip" => OnError::Skip,
                        "cancel" => OnError::Cancel,
                        _ => return Err(bad()),
                    }
                }
                "names" => {
                    o.names = match word()?.as_str() {
                        "ask" => OnName::Ask,
                        "skip" => OnName::Skip,
                        _ => return Err(bad()),
                    }
                }
                "no_trash" => {
                    o.no_trash = match word()?.as_str() {
                        "ask" => NoTrash::Ask,
                        "delete" => NoTrash::Delete,
                        "skip" => NoTrash::Skip,
                        _ => return Err(bad()),
                    }
                }
                "name" => o.name = Some(text()?),
                "follow_links" => o.follow_links = flag()?,
                "mounts" => o.mounts = flag()?,
                "replaces" => {
                    let Value::List(parts) = value else { return Err(bad()) };
                    (o.replaces, o.free) = (None, parts.is_empty());
                    if o.free {
                        continue;
                    }
                    let (dev, ino, size, mtime_ns, link, change_ns) = match &parts[..] {
                        [a, b, c, d, e] => (a, b, c, d, e, &Value::None),
                        [a, b, c, d, e, f] => (a, b, c, d, e, f),
                        _ => return Err(bad()),
                    };
                    let number = |v: &Value| match v {
                        Value::None => Ok(None),
                        Value::Int(i) => u64::try_from(*i).map(Some).map_err(|_| bad()),
                        _ => Err(bad()),
                    };
                    let time = |v: &Value| match v {
                        Value::None => Ok(None),
                        Value::Int(i) => Ok(Some(*i)),
                        _ => Err(bad()),
                    };
                    let link = match link {
                        Value::None => None,
                        Value::Text(t) => Some(t.clone()),
                        _ => return Err(bad()),
                    };
                    o.replaces = Some(Target { dev: number(dev)?, ino: number(ino)?, size: number(size)?, mtime_ns: time(mtime_ns)?, link, change_ns: time(change_ns)? });
                }
                "rights" => {
                    o.rights = match value {
                        Value::None => None,
                        _ => Some(match word()?.as_str() {
                            "keep" => Rights::Keep,
                            "owner-only" => Rights::OwnerOnly,
                            _ => return Err(bad()),
                        }),
                    }
                }
                "keep_times" => o.keep_times = flag()?,
                "keep_mode" => o.keep_mode = flag()?,
                "keep_owner" => o.keep_owner = flag()?,
                "keep_setid" => o.keep_setid = flag()?,
                "sync" => o.sync = flag()?,
                "count" => o.count = flag()?,
                "trash" => o.trash = flag()?,
                "link" => {
                    o.link = match word()?.as_str() {
                        "symbolic" => LinkKind::Symbolic,
                        "hard" => LinkKind::Hard,
                        "junction" => LinkKind::Junction,
                        _ => return Err(bad()),
                    }
                }
                "link_folder" => o.link_folder = Some(flag()?),
                "text" => o.text = Some(text()?),
                "recursive" => o.recursive = Some(flag()?),
                "follow" => o.follow = flag()?,
                "mode" => o.mode = Some(permissions()?),
                "mode_set" => o.mode_set = permissions()?,
                "mode_clear" => o.mode_clear = permissions()?,
                "uid" => o.uid = Some(owner()?),
                "gid" => o.gid = Some(owner()?),
                "mode_x" => o.mode_x = bits().and_then(|b| if b & !0o111 == 0 { Ok(b) } else { Err(bad()) })?,
                "inode_set" => o.inode_set = bits()?,
                "inode_clear" => o.inode_clear = bits()?,
                "mtime_ns" => (o.now[0], o.mtime_ns) = time_or_now()?,
                "atime_ns" => (o.now[1], o.atime_ns) = time_or_now()?,
                "ctime_ns" => (o.now[2], o.ctime_ns) = time_or_now()?,
                "attrs_set" => o.attrs_set = bits()?,
                "attrs_clear" => o.attrs_clear = bits()?,
                "algo" => {
                    o.algo = match word()?.as_str() {
                        "sha256" => Algo::Sha256,
                        "md5" => Algo::Md5,
                        "crc32" => Algo::Crc32,
                        _ => return Err(bad()),
                    }
                }
                "chunk" => {
                    let n = usize::try_from(int()?).map_err(|_| bad())?;
                    if !(4096..=64 << 20).contains(&n) {
                        return Err(bad());
                    }
                    o.chunk = n;
                }
                "format" => o.format = Some(archive::by_format(&word()?).ok_or_else(bad)?),
                "level" => o.level = u8::try_from(int()?).ok().filter(|n| *n <= 9).ok_or_else(bad)?,
                "ratio" => {
                    o.ratio = match word()?.as_str() {
                        "ask" => OnRatio::Ask,
                        "continue" => OnRatio::Continue,
                        "cancel" => OnRatio::Cancel,
                        _ => return Err(bad()),
                    }
                }
                "max_unpacked" => o.max_unpacked = u64::try_from(int()?).map_err(|_| bad())?,
                "new_names" => {
                    let Value::List(names) = value else { return Err(bad()) };
                    let text = |name: &Value| match name {
                        Value::Text(t) => Some(t.clone()),
                        _ => None,
                    };
                    o.new_names = names.iter().map(text).collect::<Option<_>>().ok_or_else(bad)?;
                }
                "away" => {
                    let pair = |value: &Value| match value {
                        Value::List(pair) => match &pair[..] {
                            [Value::Text(link), Value::Text(text)] => Some((link.clone(), text.clone())),
                            _ => None,
                        },
                        _ => None,
                    };
                    o.away = match value {
                        Value::None => Allowed::none(),
                        Value::List(pairs) => Allowed::new(pairs.iter().map(pair).collect::<Option<Vec<_>>>().ok_or_else(bad)?),
                        _ => return Err(bad()),
                    };
                }
                other => {
                    if o.find.set(other, value) != Some(true) {
                        return Err(bad());
                    }
                }
            }
        }
        Ok(o)
    }
}

/// Is `spec` a job that can be taken? `invalid-argument` says why not.
pub fn check(spec: &Spec) -> Result<()> {
    let bad = |why: &str| Err(Error::new(Code::InvalidArgument).with_detail(why));
    let everywhere = spec.kind == Kind::Find && spec.options.find.roots;
    if spec.sources.is_empty() != everywhere {
        return bad(if everywhere { "a search over all roots takes no source" } else { "a job needs a source" });
    }
    compare::check(spec)?;
    let needs_destination = matches!(spec.kind, Kind::Copy | Kind::Move | Kind::Link | Kind::Pack);
    if needs_destination && spec.destination.is_none() {
        return bad("this job needs a destination");
    }
    if !needs_destination && spec.kind != Kind::Checksum && spec.destination.is_some() {
        return bad("this job takes no destination");
    }
    if spec.options.name.is_some() && spec.sources.len() != 1 {
        return bad("a new name needs exactly one source");
    }
    if spec.options.text.is_some() && spec.sources.len() != 1 {
        return bad("a link text needs exactly one source");
    }
    if spec.options.follow_links && !matches!(spec.kind, Kind::Copy | Kind::Find | Kind::Sync) {
        // a move that followed a link would empty what the link points to
        return bad("follow_links is for a copy");
    }
    if (spec.options.replaces.is_some() || spec.options.free) && (spec.kind != Kind::Copy || spec.sources.len() != 1) {
        return bad("replaces is for a copy of one file");
    }
    if spec.options.rights.is_some() && spec.options.replaces.is_none() && !spec.options.free && spec.kind != Kind::Sync {
        return bad("rights is for a copy with replaces");
    }
    if spec.options.rights == Some(Rights::Keep) && spec.options.free {
        return bad("there are no rights to keep where nothing was");
    }
    if spec.kind == Kind::Rename && spec.options.new_names.len() != spec.sources.len() {
        return bad("a rename needs one new name for each source");
    }
    if spec.kind == Kind::Find {
        find::check(&spec.options.find)?;
    }
    if let (Kind::Pack, Some(dest)) = (spec.kind, spec.destination.as_ref()) {
        if !dest.is_local() || dest.is_root() {
            return bad("a new archive is a file of this machine");
        }
        pack_format(spec, dest)?;
    }
    Ok(())
}

fn pack_format(spec: &Spec, dest: &Location) -> Result<&'static Format> {
    match spec.options.format.or_else(|| archive::by_name(&dest.name())) {
        None => Err(Error::new(Code::InvalidArgument).with_detail("no format for this file name")),
        Some(f) if !f.makes => Err(Error::unsupported("this format is not made here").with_detail(f.name)),
        Some(f) => Ok(f),
    }
}

/// Runs the job on the calling thread (the job's own).
pub fn run(job: &Job) -> Result<()> {
    let work = job.spec.options.work();
    match &work {
        Some(Work::Compare(out)) => return compare::walk::run(job, out),
        Some(Work::Twins(out)) => return compare::twins::run(job, out),
        _ if job.spec.kind == Kind::Find => return find::run(job),
        _ => {}
    }
    let mut run = Run {
        job,
        ctl: job.ctl.clone(),
        src_scheme: String::new(),
        dst_scheme: String::new(),
        kept: HashMap::new(),
        skip_errors: false,
        chain: Vec::new(),
        buf: Vec::new(),
        look_again: false,
        made: Vec::new(),
        batches: Vec::new(),
        late: false,
        moved: HashMap::new(),
        fatal: false,
        unpacked: 0,
        taken: 0,
        away: job.through.destination.clone(),
        left_away: None,
        did: temp::Moved::default(),
        mounts: Mounts::read(),
        looked_at: 0,
        source_dev: None,
        step: None,
        source: None,
        old: None,
        compared: None,
        sum: None,
        shift: Shift::default(),
        clears: None,
        cleared: false,
        apart: false,
        looked: Default::default(),
        seen: None,
        written: None,
        synced: Vec::new(),
        ahead: Ahead::Unseen,
        open_ends: 0,
    };
    let plan = match &work {
        Some(Work::Sync(plan)) => Some(plan),
        _ => None,
    };
    let done = match job.spec.kind {
        Kind::Copy => run.transfer(false),
        Kind::Move => run.transfer(true),
        Kind::Delete => run.delete(),
        Kind::Mkdir => run.mkdir(),
        Kind::Link => run.link(),
        Kind::Attrs => run.attrs(),
        Kind::Checksum => run.checksum(),
        Kind::Size => run.size(),
        Kind::Parts => run.parts(),
        Kind::Pack => run.pack(),
        Kind::Rename => run.rename(),
        Kind::Verify => run.verify(),
        Kind::Sync => plan.map_or(Ok(()), |plan| run.sync(plan)),
        Kind::Find | Kind::Compare | Kind::Duplicates => Ok(()),
    };
    // on an error the archives stay as they were: the batches are dropped
    let done = done.and_then(|()| run.finish());
    if done.is_err() {
        // what was done in an archive that was not written was not done
        let real = |text: &Text| Location::parse(text).is_ok_and(|loc| loc.is_local());
        run.did.renamed.retain(|text, _| real(text));
        run.did.gone.retain(real);
    }
    temp::follow(job.shared(), &job.through.panels, &run.did);
    if let Some(plan) = plan {
        run.settle(plan, done.is_ok());
    }
    done
}

/// What became of one entry.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Out {
    Done,
    /// It, or something in it, was left where it was.
    Left,
}

enum Decision {
    Retry,
    Skip,
}

/// `Decision` for a call that names the destination entry: the user may
/// have given another name for it.
enum Next {
    Retry,
    Skip,
    Name(Text),
}

enum Conflict {
    Overwrite,
    /// Left out by an answer or an option; the log has the line `skipped`,
    /// and the caller counts it.
    Skip,
    /// Left out, and the log has the line already.
    Left,
    Rename(Text),
    Append,
    Resume,
}

/// What a job wrote in one destination folder while it fills that folder
/// (module text, "Twins"): what the entries are, and for an entry that
/// cannot say what it is, its name without regard to case.
#[derive(Default)]
struct Made {
    ids: HashSet<(u64, u64)>,
    names: HashSet<Text>,
}

/// A name for an entry that exists for a moment beside `name`:
/// `<start of name>~<16 random hex digits><suffix>`.
pub(crate) fn beside(name: &Text, suffix: &str) -> Text {
    use std::hash::{BuildHasher, Hasher};
    let mut out = Text::from_code_points(name.chars().take(32));
    // the keys of a `RandomState` come from the system's random numbers
    let random = std::collections::hash_map::RandomState::new().build_hasher().finish();
    out.push_str(&format!("~{random:016x}{suffix}"));
    out
}

/// The read-only bit among `Stat::attrs` (Microsoft Learn, "File Attribute
/// Constants": FILE_ATTRIBUTE_READONLY, 0x1).
const WIN_READ_ONLY: u32 = 0x1;

/// The detail of the log line `changed` for a source that a move keeps.
const NOT_WHAT_WAS_COPIED: &str = "the source is not what was copied; it stays";

enum Same {
    No,
    /// One entry: nothing to do.
    Skip,
    /// Nothing says that they are two: left out as one entry is.
    Untold,
    /// One entry whose name changes its case. True: its number says that it is
    /// one, and a rename that replaces cannot take another one away.
    Rename(bool),
    /// Two names of one file; the source name goes.
    DropSource,
}

enum Trashed {
    Done,
    Skip,
    Delete,
}

struct Run<'a> {
    job: &'a Job,
    ctl: Control,
    /// The schemes of the source in hand and of the destination, for the
    /// location texts of events and log lines.
    src_scheme: String,
    dst_scheme: String,
    /// Answers given "for all": by question kind, for `error` by kind and code.
    kept: HashMap<String, Answer>,
    skip_errors: bool,
    /// What the destination folder and the folders above it are, and below
    /// the start the destination folders the job is in.
    chain: Vec<(u64, u64)>,
    buf: Vec<u8>,
    /// An append found another file than the one that was asked about.
    look_again: bool,
    /// What the job wrote in the destination folders it is filling, the
    /// innermost folder last.
    made: Vec<Made>,
    /// Archives this job changes, with their schemes.
    batches: Vec<(String, Box<dyn Batch>)>,
    /// The destination is one of them: a move removes its sources when the
    /// archive is complete.
    late: bool,
    /// By source location: what was moved into an archive and is still here
    /// (None: a folder).
    moved: HashMap<Text, Option<Facts>>,
    /// The error in hand ends the job, whatever the options say.
    fatal: bool,
    /// Bytes and entries that came out of archives.
    unpacked: u64,
    taken: u64,
    /// The links that lead away and may be passed on the way to the source
    /// in hand (or to the destination, as long as none is): those of the
    /// option `away`, and those the user said yes to with this row of a temp
    /// panel (`temp.rs`, "Held rows"). A folder that is open keeps those it
    /// was opened with.
    away: Allowed,
    /// The first entry that was left out for the want of its pair.
    left_away: Option<Error>,
    /// For the rows of the panels the sources came from.
    did: temp::Moved,
    /// The table of mounts, for a job that removes; its stamp when the source
    /// in hand was looked at; and the device the source was on then.
    mounts: Mounts,
    looked_at: u64,
    source_dev: Option<u64>,
    /// What the compare saw at the name of the file the step in hand of a sync
    /// writes (`syncing.rs`).
    step: Option<Saw>,
    /// What the compare saw of the file that step copies, with what the last
    /// look told besides: the file that is opened has to be it.
    source: Option<crate::compare::Side>,
    /// With the option `verify` of the compare: the file that step replaces, as
    /// the compare saw it, and the compare.
    old: Option<crate::compare::Side>,
    compared: Option<Arc<crate::compare::Compared>>,
    /// The sum of what was read of the file in hand, where the compare has one
    /// of it.
    sum: Option<Sha256>,
    /// What a sync changes in the times it writes.
    shift: Shift,
    /// The folder a sync takes away for the file it writes, when the bytes of
    /// the file are there. None as soon as that was tried.
    clears: Option<syncing::Clears>,
    /// The folder is gone.
    cleared: bool,
    /// The file the last copy wrote, where files have numbers.
    written: Option<(u64, u64)>,
    /// The source folder in hand is another one than the folder it is merged
    /// with, so that it may go when it is empty (`same_folder`). What is below two
    /// folders is two as well.
    apart: bool,
    /// The scheme of the source and the paths of the last two folders that
    /// `same_folder` looked at, and whether they are one: the files of a folder
    /// come one after the other.
    looked: std::cell::RefCell<Option<(String, Text, Text, bool)>>,
    /// The file in hand, the source of a move on a server, as a look found it that
    /// was not what the listing said: a second try takes it so.
    seen: Option<Stat>,
    /// The steps of a sync that were done, with what is there now.
    synced: Vec<(usize, Option<(Text, Side)>)>,
    /// How the source of a move in hand is in the totals.
    ahead: Ahead,
    /// Sources of a move whose part in the totals is not known yet.
    open_ends: usize,
}

/// How a source of a move is in the totals before the move comes to it
/// (`Run::count_ahead`).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Ahead {
    /// Not at all.
    Unseen,
    /// As one entry, with its bytes when it is a file.
    One,
    /// As one entry: what it is and how much shows when its turn comes.
    Later,
    /// With everything in it.
    All,
}

/// The compare option `offset` for the side a step of a sync writes to: the
/// time of a copy is that of its source with `ns` added. `now`: a file whose
/// time is not kept gets that of now, shifted, instead of the one the system
/// gives.
#[derive(Clone, Copy, Default)]
struct Shift {
    ns: i128,
    now: bool,
}

/// What had the name of a file that a sync writes.
enum Saw {
    /// As `Options::replaces`.
    Entry(Target),
    /// As `Options::free`.
    Nothing,
}

/// The folder `Run::look_into` keeps: where it is, by which links it was
/// come to, and the folder.
type LookedInto = (Location, Allowed, Box<dyn Dir>);

/// Sources with the links that may be passed on the way to each.
type Sources = Vec<(Location, Allowed)>;

/// What a file was when it was read: what it is, its size and its time.
#[derive(Clone, Debug, PartialEq)]
struct Facts {
    id: Option<(u64, u64)>,
    size: Option<u64>,
    mtime_ns: Option<i128>,
}

impl Facts {
    fn of(stat: &Stat) -> Facts {
        Facts { id: stat.dev.zip(stat.ino), size: stat.size, mtime_ns: stat.mtime_ns }
    }
}

/// Takes out of the changes of a folder those that come after its content: the
/// times, which the work in it changes, and the flags that lock it.
fn after_content(attrs: &mut Attrs) -> Attrs {
    let mut last = Attrs {
        mtime_ns: attrs.mtime_ns.take(),
        atime_ns: attrs.atime_ns.take(),
        ctime_ns: attrs.ctime_ns.take(),
        ..Attrs::default()
    };
    if let Some((set, clear)) = attrs.inode {
        let locks = set & crate::inode::LOCKS;
        attrs.inode = Some((set & !locks, clear)).filter(|(set, clear)| (set | clear) != 0);
        last.inode = (locks != 0).then_some((locks, 0));
    }
    last
}

fn location_text(scheme: &str, path: &Text) -> Text {
    Location { scheme: scheme.to_string(), path: path.clone() }.to_text()
}

fn identity_of(entry: &Entry) -> Option<(u64, u64)> {
    let st = entry.stat.as_ref()?;
    Some((st.dev?, st.ino?))
}

/// Why an entry is left that may be the one at the destination name.
fn untold() -> Error {
    Error::new(Code::Other(SAME_FILE)).with_detail("the volume does not say whether the two are one")
}

/// The same for a move out of what may be a mount of the server it goes to
/// (`hearsay`); `what` they have in common.
fn may_be_itself(what: &str) -> Error {
    Error::new(Code::Other(SAME_FILE)).with_detail(format!("the target has {what} of the source and may be the same one by another way"))
}

/// Can the source side speak from what it kept? A folder of this machine may be the
/// mount of a server, by a program that keeps listings. Where the other folder is one
/// of a server, a name that the first does not show can be there all the same. (A
/// session looks each time.)
fn hearsay(sdir: &dyn Dir, ddir: &dyn Dir) -> bool {
    !sdir.untrusted() && ddir.untrusted() && !ddir.in_archive()
}

/// Has the file `there` the size of the source, and its time as far as both tell it?
/// Times less than two seconds apart count as one, also with whole quarter hours up to
/// a day between them: one of the two sides can show the time of another zone. A whole
/// minute says nothing: it may be cut (a list of an FTP server).
fn alike(entry: &Entry, there: &Entry) -> bool {
    const SECOND: u128 = 1_000_000_000;
    const QUARTER: u128 = 900 * SECOND;
    let one = |a: i128, b: i128| {
        let (apart, over) = (a.abs_diff(b), a.abs_diff(b) % QUARTER);
        over.min(QUARTER - over) < 2 * SECOND && apart < 86_402 * SECOND
    };
    let facts = |entry: &Entry| entry.stat.as_ref().map_or((None, None), |st| (st.size, st.mtime_ns.filter(|ns| ns % 60_000_000_000 != 0)));
    let ((size, time), (there_size, there_time)) = (facts(entry), facts(there));
    size == there_size && time.zip(there_time).is_none_or(|(a, b)| one(a, b))
}

fn size_of(entry: &Entry) -> u64 {
    entry.stat.as_ref().and_then(|s| s.size).unwrap_or(0)
}

/// The entry `name` of `dir` itself, or None when there is none.
fn stat_opt(dir: &dyn Dir, name: &Text, ctl: &Control) -> Result<Option<Entry>> {
    match dir.stat(name, false, ctl) {
        Ok(entry) => Ok(Some(entry)),
        Err(e) if e.code == Code::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn list_all(dir: &dyn Dir, ctl: &Control) -> Result<Vec<Entry>> {
    let mut found = Vec::new();
    dir.list(ctl, &mut |entry| {
        found.push(entry);
        Ok(())
    })?;
    Ok(found)
}

/// The kind of the copy of the link `entry`: what the link itself is, and
/// no question to its target (module text, "Links").
fn as_source(kind: LinkKind, entry: &Entry) -> LinkKind {
    match kind {
        LinkKind::Symbolic if entry.is_dir() => LinkKind::SymbolicFolder,
        LinkKind::Symbolic => LinkKind::SymbolicFile,
        other => other,
    }
}

/// The text of a link of an archive as this system writes it, when a link
/// with that text, `depth` folders below the folder that is copied into,
/// stays in there. Nothing is looked up.
fn safe_link(text: &Text, depth: u32, ddir: &dyn Dir) -> Option<Text> {
    use archive::names;
    if !names::stays_inside(text, depth) {
        return None;
    }
    // the entry it leads to has such a name here
    let text = &ddir.fit_name(text.clone());
    // each step but the ".." at the start is one name on this system too
    let steps = names::steps(text)?;
    if !steps.iter().skip_while(|s| s.as_bytes() == b"..").all(|s| ddir.check_name(s).is_ok()) {
        return None;
    }
    if !cfg!(windows) {
        return Some(text.clone());
    }
    Some(Text::from_code_points(text.chars().map(|c| if c == '/' as u32 { '\\' as u32 } else { c })))
}

/// Are the mode bits of an entry of `sdir` cut for its copy in `ddir`
/// (module text, "Archives" and "Servers")? What comes out of an archive,
/// wherever it goes; what comes from a server, in a place that is trusted.
fn cuts_mode(sdir: &dyn Dir, ddir: &dyn Dir) -> bool {
    sdir.in_archive() || (sdir.untrusted() && !ddir.untrusted())
}

/// Is the text of a link of `sdir` looked at before the link is made in
/// `ddir`? When it goes to a place that is trusted, and when it comes out
/// of an archive and does not go into one.
fn checks_link(sdir: &dyn Dir, ddir: &dyn Dir) -> bool {
    sdir.untrusted() && (!ddir.untrusted() || (sdir.in_archive() && !ddir.in_archive()))
}

/// Entries a job goes through when it follows the links of an archive or a
/// server: with links to folders a small archive can have any number of
/// paths, and a server does not tell which folder is which.
fn most_taken(_spec: &Spec) -> u64 {
    #[cfg(test)]
    if let Some(n) = _spec.most_taken {
        return n;
    }
    archive::MAX_NODES as u64
}

/// Takes the source `name` of `dir` away after it was read as `was`: only as what
/// was read, by its number, or by its size and its times where it has none. By the
/// name alone in an archive, where nobody else is at work, and on a server that
/// tells neither.
fn remove_read(dir: &dyn Dir, name: &Text, was: Option<&Stat>, ctl: &Control) -> Result<()> {
    let told = |was: &Stat| was.ino.is_some() || (!dir.in_archive() && (was.size.is_some() || was.mtime_ns.is_some()));
    match was {
        Some(was) if !dir.untrusted() || told(was) => dir.remove_same(name, was, ctl),
        _ => dir.remove(name, ctl),
    }
}

/// The error `mount-inside` when the entry `name` of `dir` is a folder that a
/// mount of another machine is in (module text).
fn mount_inside(mounts: &Mounts, dir: &dyn Dir, name: &Text, ctl: &Control) -> Option<Error> {
    // (Windows has no table of mounts, and nothing else has one either)
    if cfg!(windows) || dir.as_any().downcast_ref::<LocalDir>().is_none() {
        return None;
    }
    if !is_real_folder(&dir.stat(name, false, ctl).ok()?) {
        return None;
    }
    // (without a table the walk has the rule: `Run::other_mount`)
    if mounts.is_blind() || !mounts.any_away() {
        return None;
    }
    let by_name = dir.true_path().map(|folder| LocalProvider.join(&folder, name));
    let path = match &by_name {
        // (it is a mount itself: the table has its path, and it is not asked)
        Some(path) if mounts.knows(path) => by_name,
        // the system's own spelling, for a folder that is blind to case
        _ => dir.open_dir(name, false, ctl).map_or(by_name, |held| held.true_path()),
    };
    let error = Error::new(Code::Other(MOUNT_INSIDE)).with_path(&dir.child_path(name));
    let Some(path) = path else {
        return Some(error.with_detail("the path of the folder is not known, and there are mounts of another machine").with_reason(reason::UNKNOWN));
    };
    let found = mounts.away_below(&path);
    if found.is_empty() {
        return None;
    }
    Some(error.with_detail(mounts_named(&found)))
}

/// The detail of `mount-inside` for the mounts at `found` (module text).
fn mounts_named(found: &[Text]) -> String {
    let mut detail = format!("{} mounts of another machine in the folder", found.len());
    for point in found.iter().take(MOUNTS_NAMED) {
        detail.push('\n');
        detail.extend(point.to_string_lossy().chars().map(|c| if c.is_control() { '?' } else { c }));
    }
    detail
}

fn is_real_folder(entry: &Entry) -> bool {
    entry.is_dir() && !entry.is_link()
}

/// Is `loc`, or the file of the archive it is in, on another machine, or is it
/// come to by a link of `away`? By the texts and the tables of this machine;
/// nobody is asked.
fn is_elsewhere(loc: &Location, away: &Allowed, table: &mut Away) -> bool {
    if let Some((file, _)) = loc.nested_parts() {
        return is_elsewhere(&file, away, table);
    }
    SITES.contains(&loc.scheme.as_str()) || (loc.scheme == LOCAL && (table.holds(&loc.path) || away.is_passed_to(loc)))
}

impl<'a> Run<'a> {
    fn o(&self) -> &'a Options {
        &self.job.spec.options
    }

    /// The entry a copy is to replace, and no other.
    fn replaces(&self) -> Option<&Target> {
        match &self.step {
            Some(Saw::Entry(target)) => Some(target),
            Some(Saw::Nothing) => None,
            None => self.o().replaces.as_ref(),
        }
    }

    /// Is a file written only while nothing has the name?
    fn needs_free(&self) -> bool {
        match &self.step {
            Some(saw) => matches!(saw, Saw::Nothing),
            None => self.o().free,
        }
    }

    /// What becomes of the rights of the new file. In a sync the option is for
    /// the files that are replaced: one whose name was free has the rights that
    /// every copy has.
    fn rights(&self) -> Option<Rights> {
        self.o().rights.filter(|_| !matches!(self.step, Some(Saw::Nothing)))
    }

    fn src_text(&self, dir: &dyn Dir, name: &Text) -> Text {
        location_text(&self.src_scheme, &dir.child_path(name))
    }

    fn dst_text(&self, dir: &dyn Dir, name: &Text) -> Text {
        location_text(&self.dst_scheme, &dir.child_path(name))
    }

    // ---- errors and questions -------------------------------------------------

    /// What to do about a failed call: the options, an answer kept "for
    /// all", or a question. `Err` ends the job.
    fn on_error(&mut self, e: Error, path: &Text) -> Result<Decision> {
        if e.code == Code::Cancelled || self.fatal {
            return Err(e);
        }
        if e.leads_away() {
            // no question: the way to go there is the pair of the link
            self.leave_for(&e, path);
            self.left_away.get_or_insert(e);
            return Ok(Decision::Skip);
        }
        // the path the provider named says more (the part file, the
        // destination); it is a location text when both sides are local
        let local = crate::location::LOCAL;
        let about = match e.path.as_ref() {
            Some(p) if self.src_scheme == local && (self.dst_scheme.is_empty() || self.dst_scheme == local) => p.clone(),
            _ => path.clone(),
        };
        let code = e.code.as_str();
        let key = format!("error:{code}");
        let choice = if self.skip_errors {
            "skip".to_string()
        } else {
            match self.o().errors {
                OnError::Skip => "skip".to_string(),
                OnError::Cancel => return Err(Error { path: e.path.or(Some(about)), ..e }),
                OnError::Ask => match self.kept.get(&key) {
                    Some(answer) => answer.choice.clone(),
                    None => {
                        let answer = self.job.ask(Question::new("error", code, &about))?;
                        if answer.for_all && answer.choice != "retry" {
                            self.kept.insert(key, answer.clone());
                        }
                        answer.choice
                    }
                },
            }
        };
        match choice.as_str() {
            "retry" => Ok(Decision::Retry),
            other => {
                if other == "skip-all" {
                    self.skip_errors = true;
                }
                self.job.log_error(LogKind::Error, &e, &about);
                self.job.update(|c| c.errors += 1);
                Ok(Decision::Skip)
            }
        }
    }

    /// Calls `f` until it works or the error is skipped (None).
    fn guarded<T>(&mut self, path: &Text, mut f: impl FnMut(&mut Run<'a>) -> Result<T>) -> Result<Option<T>> {
        loop {
            self.job.checkpoint()?;
            match f(self) {
                Ok(v) => return Ok(Some(v)),
                Err(e) => match self.on_error(e, path)? {
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(None),
                },
            }
        }
    }

    /// Takes the source `name` away when its copy is complete: the entry
    /// that was read (`was`, its facts then), and nothing else that has the
    /// name by now (module text). `Some(false)`: it is not what was read,
    /// and it stays; that is logged as `changed` and counted as an error.
    /// None: an error was skipped, and it stays.
    fn drop_source(&mut self, sdir: &dyn Dir, name: &Text, spath: &Text, was: Option<&Stat>) -> Result<Option<bool>> {
        // "retry" tries the removal again, not the copy
        let gone = self.guarded(spath, |run| match remove_read(sdir, name, was, &run.ctl) {
            Err(e) if e.code == Code::Other(CHANGED) => Ok(false),
            other => other.map(|()| true),
        })?;
        if gone == Some(false) {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, CHANGED, spath, 0, Some(NOT_WHAT_WAS_COPIED));
        }
        Ok(gone)
    }

    /// Is the source `name` left as it is because of a mount in it? Then it
    /// has its log line. `Err` ends the job.
    fn keeps_mounts(&mut self, dir: &dyn Dir, name: &Text) -> Result<bool> {
        if !self.spares_mounts(dir) {
            return Ok(false);
        }
        self.mounts.refresh();
        self.looked_at = self.mounts.stamp();
        self.source_dev = dir.stat(name, false, &self.ctl).ok().and_then(|e| e.stat?.dev);
        match mount_inside(&self.mounts, dir, name, &self.ctl) {
            Some(e) => self.keep_mount(e, dir, name).map(|()| true),
            None => Ok(false),
        }
    }

    /// `keeps_mounts` some time after that look. `whole`: the entry is about
    /// to be renamed as a whole, and no walk will look at what is in it.
    fn keeps_new_mounts(&mut self, dir: &dyn Dir, name: &Text, whole: bool) -> Result<bool> {
        if !self.spares_mounts(dir) {
            return Ok(false);
        }
        self.mounts.refresh();
        if whole && !self.mounts.has_table() {
            if !stat_opt(dir, name, &self.ctl).is_ok_and(|entry| entry.as_ref().is_some_and(is_real_folder)) {
                return Ok(false);
            }
            let Some(detail) = self.elsewhere_in(dir, name, 0)? else { return Ok(false) };
            let error = Error::new(Code::Other(MOUNT_INSIDE)).with_path(&dir.child_path(name));
            return self.keep_mount(error.with_detail(detail).with_reason(reason::UNKNOWN), dir, name).map(|()| true);
        }
        if self.mounts.stamp() == self.looked_at {
            return Ok(false);
        }
        match mount_inside(&self.mounts, dir, name, &self.ctl) {
            Some(e) => self.keep_mount(e, dir, name).map(|()| true),
            None => Ok(false),
        }
    }

    /// Without a table of mounts: what is not on the device of the folder
    /// `name` of `dir`, or cannot be looked at, somewhere in it, as the detail
    /// of an error. None: everything is on that device.
    fn elsewhere_in(&self, dir: &dyn Dir, name: &Text, depth: u32) -> Result<Option<String>> {
        self.job.checkpoint()?;
        let named = |path: Text| mounts_named(&[path]).replacen("of another machine", "that may be of another machine", 1);
        let shut = |path: Text| format!("a folder in it cannot be read, and the system does not tell its mounts\n{}", crate::sniff::shown(&path, usize::MAX));
        let here = dir.child_path(name);
        if depth >= MAX_DEPTH {
            let deep = format!("it has more than {MAX_DEPTH} folders in each other, and the system does not tell its mounts");
            return Ok(Some(format!("{deep}\n{}", crate::sniff::shown(&here, usize::MAX))));
        }
        let opened = dir.open_dir(name, false, &self.ctl).and_then(|sub| list_all(&*sub, &self.ctl).map(|all| (sub, all)));
        let (sub, entries) = match opened {
            Ok(opened) => opened,
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(_) => return Ok(Some(shut(here))),
        };
        let dev = sub.identity().map(|id| id.0);
        // (something was mounted there since its folder was listed)
        if depth > 0 && dev != dir.identity().map(|id| id.0) {
            return Ok(Some(named(here)));
        }
        for entry in &entries {
            if dev.is_none() || entry.stat.as_ref().and_then(|s| s.dev) != dev {
                return Ok(Some(named(sub.child_path(&entry.name))));
            }
            if is_real_folder(entry) {
                if let Some(found) = self.elsewhere_in(&*sub, &entry.name, depth + 1)? {
                    return Ok(Some(found));
                }
            }
        }
        Ok(None)
    }

    /// Does the job leave mounts of another machine in `dir` alone?
    fn spares_mounts(&self, dir: &dyn Dir) -> bool {
        cfg!(unix) && !self.o().mounts && matches!(self.job.spec.kind, Kind::Delete | Kind::Move | Kind::Sync) && dir.as_any().downcast_ref::<LocalDir>().is_some()
    }

    /// Is the entry `name` of `dir`, which is on the device `dev`, in another
    /// mount that this job leaves alone (module text)? `sub`: the entry, when
    /// it is a folder and open. `top`: it is the source itself, which may be a
    /// mount as long as it is the one that was there at the first look.
    fn other_mount(&mut self, dir: &dyn Dir, name: &Text, dev: Option<u64>, sub: Option<&dyn Dir>, top: bool) -> Option<Error> {
        if dev.is_none() || !self.spares_mounts(dir) {
            return None;
        }
        let from = if top { self.source_dev } else { dir.identity().map(|id| id.0) };
        let id = || sub.map_or_else(|| dir.mount_id(Some(name)), |sub| sub.mount_id(None));
        let error = Error::new(Code::Other(MOUNT_INSIDE)).with_path(&dir.child_path(name));
        match self.mounts.crossed(dir, from, dev, id) {
            Into::Same | Into::Mount(None | Some(Apart::Own | Apart::Kernel)) => None,
            Into::Mount(Some(Apart::Away(_))) => {
                let point = dir.true_path().map_or_else(|| dir.child_path(name), |folder| LocalProvider.join(&folder, name));
                Some(error.with_detail(mounts_named(&[point])))
            }
            Into::Unknown => Some(error.with_detail("a mount that is not in the table of mounts").with_reason(reason::UNKNOWN)),
            Into::Device => Some(error.with_detail("on another device than the folder it is in").with_reason(reason::UNKNOWN)),
        }
    }

    /// The log line for the entry `name`, which stays because of `e`.
    fn keep_mount(&mut self, e: Error, dir: &dyn Dir, name: &Text) -> Result<()> {
        let path = self.src_text(dir, name);
        if self.o().errors == OnError::Cancel {
            return Err(Error { path: Some(path), ..e });
        }
        self.job.log_error(LogKind::Error, &e, &path);
        self.job.update(|c| c.errors += 1);
        Ok(())
    }

    /// Leaves an entry out because of a rule, with a log line.
    fn leave(&mut self, code: &str, path: &Text) -> Out {
        self.job.log(LogKind::LeftOut, code, path, 0, None);
        self.job.update(|c| c.skipped += 1);
        Out::Left
    }

    /// `leave` because of the error `e`.
    fn leave_for(&mut self, e: &Error, path: &Text) -> Out {
        self.job.log_error(LogKind::LeftOut, e, path);
        self.job.update(|c| c.skipped += 1);
        Out::Left
    }

    /// Is the error `exists` about the destination name `dname` itself (and
    /// not about some other name the provider used on the way)?
    fn name_taken(e: &Error, ddir: &dyn Dir, dname: &Text) -> bool {
        e.code == Code::Exists && e.path.as_ref().is_none_or(|p| *p == ddir.child_path(dname))
    }

    /// Notes that the job wrote the entry `dname` of the destination folder
    /// it is filling; `id` is what the entry is, when that is known.
    fn note_made(&mut self, dname: &Text, id: Option<(u64, u64)>) {
        let Some(made) = self.made.last_mut() else { return };
        match id {
            Some(id) => {
                made.ids.insert(id);
            }
            None => {
                made.names.insert(dname.lower());
            }
        }
    }

    /// Is `there`, which has the destination name `dname`, an entry this
    /// job wrote in the folder it is filling?
    fn is_twin(&self, dname: &Text, there: &Entry) -> bool {
        let Some(made) = self.made.last() else { return false };
        identity_of(there).is_some_and(|id| made.ids.contains(&id)) || made.names.contains(&dname.lower())
    }

    /// Gives the entry `tmp` of `ddir`, which the job made and which is
    /// complete, the name `dname`, which a file or a link has that the
    /// user gave up (module text, "Replacing"). On an error what has the
    /// name has it as before and `tmp` is where it was.
    fn put_in_place(&self, ddir: &dyn Dir, tmp: &Text, dname: &Text) -> Result<()> {
        // what has the name now: the question was asked a while ago
        let old = match ddir.stat(dname, false, &self.ctl) {
            Ok(old) => old,
            // nothing any more: the name is free
            Err(e) if e.code == Code::NotFound => return ddir.rename_to(tmp, ddir, dname, false, &self.ctl),
            Err(e) => return Err(e),
        };
        if is_real_folder(&old) {
            // never renamed and never removed
            return Err(Error::new(Code::Other(FOLDER_IN_THE_WAY)).with_path(&self.dst_text(ddir, dname)));
        }
        // in one step, where the system renames the one over the other: a
        // file or a link over a file or a link (on Windows a link to a
        // folder is a folder, and no folder is renamed over anything)
        let new = ddir.stat(tmp, false, &self.ctl)?;
        let one_step = !is_real_folder(&new) && !(cfg!(windows) && (new.is_dir() || old.is_dir()));
        if one_step {
            match ddir.rename_to(tmp, ddir, dname, true, &self.ctl) {
                // a provider that has no rename that replaces
                Err(e) if e.code == Code::Unsupported => {}
                // done, or an error like any other
                other => return other,
            }
        }
        // else the old entry steps aside, the new one takes the name, and
        // then the old one goes; but not one the system would not let a
        // rename replace
        if ddir.caps().has(Caps::WIN_ATTRS) && old.stat.as_ref().is_some_and(|s| s.attrs & WIN_READ_ONLY != 0) {
            return Err(Error::new(Code::Permission).with_path(&self.dst_text(ddir, dname)).with_detail("read-only"));
        }
        let aside = beside(dname, OLD_SUFFIX);
        ddir.rename_to(dname, ddir, &aside, false, &self.ctl)?;
        // not to be stopped half way: the calls below do not take a cancel
        let ctl = Control::new();
        if let Err(e) = ddir.rename_to(tmp, ddir, dname, false, &ctl) {
            if let Err(back) = ddir.rename_to(&aside, ddir, dname, false, &ctl) {
                // it is not lost: it has the other name, and the log says so
                self.job.log(LogKind::Note, back.code.as_str(), &self.dst_text(ddir, &aside), back.errno, Some("what had the name is kept under this name"));
            }
            return Err(e);
        }
        // a file or a link. A folder that got the name in the last moment
        // is not removed by this call: it stays under the other name, and
        // the log says so
        if let Err(e) = ddir.remove(&aside, &ctl) {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, e.code.as_str(), &self.dst_text(ddir, &aside), e.errno, Some("what had the name is kept under this name"));
        }
        Ok(())
    }

    /// A name for the destination that can be one there: `name`, or the one
    /// an answer gives. None: the entry is left out. A name from another
    /// kind of place may be bytes that are no text (`Dir::fit_name`); one of
    /// this machine is a name here already.
    fn good_name(&mut self, spath: &Text, ddir: &dyn Dir, mut name: Text) -> Result<Option<Text>> {
        loop {
            // every round but the last asks a question; a cancel ends it
            self.job.checkpoint()?;
            if self.src_scheme != crate::location::LOCAL {
                name = ddir.fit_name(name);
            }
            let Err(e) = ddir.check_name(&name) else {
                return Ok(Some(name));
            };
            match self.other_name(spath, ddir, &e)? {
                Some(given) => name = given,
                None => return Ok(None),
            }
        }
    }

    /// Another name for the source `spath`, whose name cannot be one in
    /// the folder `ddir` (`e` says why): the option `names`, an answer kept
    /// "for all", or the `name` question. None: the entry is left out, and
    /// the log has its line. The name that is given is not checked here.
    fn other_name(&mut self, spath: &Text, ddir: &dyn Dir, e: &Error) -> Result<Option<Text>> {
        let code = e.code.as_str();
        let given = match self.o().names {
            OnName::Skip => None,
            OnName::Ask => match self.kept.get("name") {
                Some(_) => None,
                None => {
                    let mut q = Question::new("name", code, spath);
                    q.other = Some(location_text(&self.dst_scheme, ddir.path()));
                    let answer = self.job.ask(q)?;
                    if answer.choice == "rename" {
                        answer.name
                    } else {
                        if answer.for_all {
                            self.kept.insert("name".to_string(), answer);
                        }
                        None
                    }
                }
            },
        };
        if given.is_none() {
            self.job.log(LogKind::LeftOut, code, spath, e.errno, e.detail.as_deref());
            self.job.update(|c| c.skipped += 1);
        }
        Ok(given)
    }

    /// Did the destination folder `ddir` refuse a name of its own entries
    /// as a name (`invalid-name`: too long, a character the file system
    /// does not take)? The error must be about an entry of that folder
    /// (the name itself, or one the provider made of it: a part file), or
    /// about no path at all; `invalid-name` about any other place is an
    /// error like any other.
    fn name_refused(e: &Error, ddir: &dyn Dir) -> bool {
        if e.code != Code::InvalidName {
            return false;
        }
        let Some(path) = e.path.as_ref() else { return true };
        let bytes = path.as_bytes();
        let at = bytes.iter().rposition(|&b| b == b'/' || (cfg!(windows) && b == b'\\')).map_or(0, |i| i + 1);
        Text::from_generalized(&bytes[at..]).is_some_and(|last| ddir.child_path(&last) == *path)
    }

    /// `on_error` for a call that looked at the destination name or was to
    /// make the entry under it: a name the destination refuses is the
    /// `name` question (`other_name`), which takes another name, and no
    /// `error` question, which could only try the same name again. After
    /// "skip-all" it is an error like the others.
    fn on_name_error(&mut self, e: Error, path: &Text, spath: &Text, ddir: &dyn Dir) -> Result<Next> {
        if Self::name_refused(&e, ddir) && !self.skip_errors && !self.fatal {
            return Ok(match self.other_name(spath, ddir, &e)? {
                Some(name) => Next::Name(name),
                None => Next::Skip,
            });
        }
        Ok(match self.on_error(e, path)? {
            Decision::Retry => Next::Retry,
            Decision::Skip => Next::Skip,
        })
    }

    /// A name like `name` that is free in `dir`: "name (2).ext".
    fn free_name(&self, dir: &dyn Dir, name: &Text) -> Result<Text> {
        let bytes = name.as_bytes();
        let dot = bytes.iter().rposition(|&b| b == b'.').filter(|&at| at > 0).unwrap_or(bytes.len());
        for n in 2..10_000u32 {
            self.job.checkpoint()?;
            let mut made = bytes[..dot].to_vec();
            made.extend_from_slice(format!(" ({n})").as_bytes());
            made.extend_from_slice(&bytes[dot..]);
            let Some(candidate) = Text::from_generalized(&made) else { break };
            if stat_opt(dir, &candidate, &self.ctl)?.is_none() {
                return Ok(candidate);
            }
        }
        Err(Error::new(Code::Limit).with_path(name).with_detail("no free name"))
    }

    /// The destination name is taken by `there`: what now?
    fn conflict(
        &mut self,
        spath: &Text,
        dpath: &Text,
        src: &Entry,
        there: &Entry,
        ddir: &dyn Dir,
        dname: &Text,
        files: bool,
    ) -> Result<Conflict> {
        let twin = self.is_twin(dname, there);
        // a folder where a file or a link should go is never written over
        let folder = is_real_folder(there) && (!src.is_dir() || src.is_link());
        let code = if twin {
            TWIN
        } else if folder {
            FOLDER_IN_THE_WAY
        } else {
            "exists"
        };
        let policy = match self.o().exists {
            Exists::Ask => None,
            Exists::Overwrite => Some("overwrite"),
            Exists::Skip => Some("skip"),
            Exists::Rename => Some("rename"),
            Exists::Append => Some("append"),
            Exists::Resume => Some("resume"),
            Exists::Newer => Some("newer"),
        };
        let (choice, given) = match policy {
            Some(word) => (word.to_string(), None),
            // an answer "for all" was given about entries that were there
            // before the job; a twin is asked about each time
            None => match self.kept.get("exists").filter(|_| !twin) {
                Some(answer) => (answer.choice.clone(), None),
                None => {
                    let mut q = Question::new("exists", code, dpath);
                    q.other = Some(spath.clone());
                    let (s, d) = (src.stat.as_ref(), there.stat.as_ref());
                    q.src_size = s.and_then(|s| s.size);
                    q.src_mtime_ns = s.and_then(|s| s.mtime_ns);
                    q.dst_size = d.and_then(|s| s.size);
                    q.dst_mtime_ns = d.and_then(|s| s.mtime_ns);
                    let answer = self.job.ask(q)?;
                    if answer.for_all && !twin {
                        self.kept.insert("exists".to_string(), Answer { name: None, ..answer.clone() });
                    }
                    (answer.choice, answer.name)
                }
            },
        };
        let writes = !matches!(choice.as_str(), "skip" | "rename");
        if writes && (folder || (twin && policy.is_some())) {
            // a policy never writes over what the job wrote itself, and
            // nothing writes over a folder: logged, and the source stays
            self.job.log(LogKind::LeftOut, code, dpath, 0, None);
            self.job.update(|c| c.skipped += 1);
            return Ok(Conflict::Left);
        }
        Ok(match choice.as_str() {
            "overwrite" => Conflict::Overwrite,
            "rename" => Conflict::Rename(match given {
                Some(name) => name,
                None => self.free_name(ddir, dname)?,
            }),
            "append" if files => Conflict::Append,
            "resume" if files => Conflict::Resume,
            "newer" => {
                let newer = match (src.stat.as_ref().and_then(|s| s.mtime_ns), there.stat.as_ref().and_then(|s| s.mtime_ns)) {
                    (Some(s), Some(d)) => s > d,
                    _ => false,
                };
                if newer {
                    Conflict::Overwrite
                } else {
                    self.job.log(LogKind::LeftOut, SKIPPED, spath, 0, Some("not newer than what is there"));
                    Conflict::Skip
                }
            }
            "skip" => {
                self.job.log(LogKind::LeftOut, SKIPPED, spath, 0, None);
                Conflict::Skip
            }
            _ => {
                self.job.log(LogKind::LeftOut, SKIPPED, spath, 0, Some("append and resume are for a file onto a file"));
                Conflict::Skip
            }
        })
    }

    /// Are the source entry and the entry `there` at the destination name
    /// one file? By what they are, never by their paths (module text).
    fn same(&self, sdir: &dyn Dir, name: &Text, entry: &Entry, ddir: &dyn Dir, dname: &Text, there: &Entry) -> Same {
        let moving = self.job.spec.kind == Kind::Move;
        let looked = if identity_of(entry).is_some() { None } else { sdir.stat(name, self.o().follow_links, &self.ctl).ok() };
        let entry_now = looked.as_ref().unwrap_or(entry);
        let (Some(s), Some(d)) = (identity_of(entry_now), identity_of(there)) else {
            // a provider that cannot tell: one path is one entry
            let one_place = self.src_scheme == self.dst_scheme && sdir.path() == ddir.path();
            if one_place && name == dname {
                return Same::Skip;
            }
            let pair = |e: &Entry| e.stat.as_ref().map_or((None, None), |s| (s.dev, s.ino));
            if !may_be_one(pair(entry_now), pair(there)) {
                return Same::No;
            }
            // The volume has no numbers: any two of its entries may be one. (In
            // one folder that is blind to case, one name in two spellings is, when
            // the folder has it under one of them.)
            let respelled = one_place && moving && sdir.caps().has(Caps::CASE_BLIND) && name.lower() == dname.lower();
            return if respelled && self.listed(sdir, name, dname) == Some((true, false)) { Same::Rename(false) } else { Same::Untold };
        };
        if s != d {
            return Same::No;
        }
        let dirs = (sdir.identity(), ddir.identity());
        let one_dir = dirs.0.is_some() && dirs.0 == dirs.1;
        if one_dir && name == dname {
            return Same::Skip;
        }
        // two entries (two folders, or two names in one) of a file with
        // more than one name: hard links
        let links = there.stat.as_ref().and_then(|s| s.nlink).unwrap_or(1);
        let hard_links = dirs.0.is_some() && dirs.1.is_some() && links >= 2 && !entry.is_dir() && !entry.is_link();
        // In one folder, two names for one thing are one entry that the
        // folder knows under both spellings, unless the folder lists the
        // two. Taking the source name away would take that one entry away.
        if one_dir && !(hard_links && self.both_listed(sdir, name, dname)) {
            return if moving { Same::Rename(true) } else { Same::Skip };
        }
        if hard_links {
            return if moving { Same::DropSource } else { Same::Skip };
        }
        Same::Skip
    }

    /// Has the link `dname` of `ddir` the text that was read of the source? One that
    /// cannot be read has not.
    fn one_text(&self, read: Result<(Text, LinkKind)>, ddir: &dyn Dir, dname: &Text) -> bool {
        read.is_ok_and(|(text, _)| ddir.read_link(dname, &self.ctl).is_ok_and(|(there, _)| there == text))
    }

    /// Does the folder list the two names, each as it is written? A list
    /// that cannot be read says no.
    fn both_listed(&self, dir: &dyn Dir, a: &Text, b: &Text) -> bool {
        self.listed(dir, a, b) == Some((true, true))
    }

    /// Which of the two names the folder lists, each as it is written. None: the
    /// list cannot be read.
    fn listed(&self, dir: &dyn Dir, a: &Text, b: &Text) -> Option<(bool, bool)> {
        let (mut has_a, mut has_b) = (false, false);
        let listed = dir.list(&self.ctl, &mut |e| {
            has_a |= e.name == *a;
            has_b |= e.name == *b;
            Ok(())
        });
        listed.is_ok().then_some((has_a, has_b))
    }

    /// Gives the entry `name` its other spelling `dname` in the folder it
    /// is in (`Same::Rename`, with what that says).
    fn respell(sdir: &dyn Dir, name: &Text, ddir: &dyn Dir, dname: &Text, is_one: bool, ctl: &Control) -> Result<()> {
        match sdir.rename_to(name, ddir, dname, false, ctl) {
            // A system that says the new spelling is taken (Linux, in a
            // folder that is blind to case): what has it is this entry,
            // and a rename that replaces gives it the spelling.
            Err(e) if is_one && e.code == Code::Exists => sdir.rename_to(name, ddir, dname, true, ctl),
            other => other,
        }
    }

    /// Is `made`, which the job made just now with a name that nothing else has, in
    /// this folder? (A name that can be none there is not there.)
    fn has(&self, dir: &dyn Dir, made: &Text) -> Result<bool> {
        match stat_opt(dir, made, &self.ctl) {
            Err(e) if e.code == Code::InvalidName => Ok(false),
            found => Ok(found?.is_some()),
        }
    }

    /// Do the two open folders lead to one? By their numbers on one volume; else a
    /// file is made in `b`, looked for in `a`, and taken away again (module text,
    /// "The same file twice"). None: nothing says it.
    fn same_folder(&self, a: &dyn Dir, b: &dyn Dir) -> Option<bool> {
        if a.in_archive() || b.in_archive() {
            return Some(false);
        }
        // (the numbers of two volumes say nothing: one share can be two by its names)
        if let Some((x, y)) = number_of(a).zip(number_of(b)).filter(|(x, y)| x.0 == y.0) {
            return Some(x == y);
        }
        let (a_path, b_path) = (a.path().clone(), b.path().clone());
        if let Some((scheme, x, y, one)) = &*self.looked.borrow() {
            if (scheme, x, y) == (&self.src_scheme, &a_path, &b_path) {
                return Some(*one);
            }
        }
        let looked = || -> Result<bool> {
            let options = WriteOptions { unix_mode: Some(0o600), ..WriteOptions::default() };
            let mut file = b.open_write(&beside(&Text::from("look"), NEW_SUFFIX), &options, &self.ctl)?;
            // (over FTP the file is there with its first byte, and for sure after
            // `takes_times`; that it is there is seen, not taken for granted)
            let found = file.write(b"\n").and_then(|()| {
                file.takes_times(&Attrs::default());
                match file.name_now() {
                    Some(name) if self.has(b, &name)? => self.has(a, &name),
                    _ => Err(Error::new(Code::NotFound)),
                }
            });
            file.abort();
            found
        };
        let one = looked().ok()?;
        *self.looked.borrow_mut() = Some((self.src_scheme.clone(), a_path, b_path, one));
        Some(one)
    }

    /// Is the source `name` of `sdir` what has the name `dname` in `ddir`? `made` is
    /// what the job is about to put in its place, and is in `ddir` already. `free`:
    /// `ddir` showed nothing at `dname`. None: nothing says it, since `ddir` does not
    /// show `made` either.
    fn is_itself(&self, sdir: &dyn Dir, name: &Text, ddir: &dyn Dir, dname: &Text, made: &Text, free: bool) -> Result<Option<bool>> {
        let two = number_of(sdir).zip(number_of(ddir)).is_some_and(|(s, d)| s.0 == d.0 && s != d);
        if two || sdir.in_archive() {
            return Ok(Some(false));
        }
        if !self.has(sdir, made)? {
            // (nothing is replaced at a free name, so there this is enough)
            return Ok((free || self.has(ddir, made)?).then_some(false));
        }
        // (in one folder, two names that it lists are two entries, and a free name
        // is one that it does not have)
        if name != dname && (self.both_listed(sdir, name, dname) || (free && !self.has(sdir, dname)?)) {
            return Ok(Some(false));
        }
        // the plain name of a part file can be that of an old one, which was left
        // in the source folder
        let mut plain = dname.clone();
        plain.push_str(PART_SUFFIX);
        Ok(Some(*made != plain || self.same_folder(sdir, ddir) != Some(false)))
    }

    /// What a copy gives an entry it made or replaced, of the source's
    /// attributes (module text).
    fn kept_attrs(&self, src: Option<&Stat>, sdir: &dyn Dir, ddir: &dyn Dir) -> Attrs {
        let o = self.o();
        let mut attrs = Attrs::default();
        let Some(st) = src else { return attrs };
        if o.keep_times {
            attrs.mtime_ns = st.mtime_ns.map(|ns| ns.saturating_add(self.shift.ns));
            attrs.atime_ns = st.atime_ns;
        } else if self.shift.now {
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH);
            attrs.mtime_ns = now.ok().map(|d| (d.as_nanos() as i128).saturating_add(self.shift.ns));
        }
        let (from, to) = (sdir.caps(), ddir.caps());
        // is the new entry given the source's owner?
        let owned = o.keep_owner && from.has(Caps::OWNER) && to.has(Caps::OWNER) && st.uid.is_some() && st.gid.is_some();
        if o.keep_mode {
            if from.has(Caps::MODE) && to.has(Caps::MODE) {
                attrs.mode = st.mode.map(|m| {
                    let mut bits = m & 0o777;
                    if o.keep_setid {
                        // only on an entry that belongs to the source's owner
                        let same_user = owned || ddir.new_owner().is_some_and(|(uid, _)| st.uid == Some(uid));
                        if same_user {
                            bits |= m & 0o5000;
                        }
                        if owned {
                            bits |= m & 0o2000;
                        }
                    }
                    if cuts_mode(sdir, ddir) {
                        // nothing for others to write, and a folder its
                        // owner can work in
                        bits &= 0o755;
                        if m & 0o170_000 == 0o040_000 {
                            bits |= 0o700;
                        }
                    }
                    bits
                });
            }
            if from.has(Caps::WIN_ATTRS) && to.has(Caps::WIN_ATTRS) {
                // read-only, hidden, system, archive
                attrs.win_attrs = Some(st.attrs & 0x27);
            }
        }
        if o.keep_owner && from.has(Caps::OWNER) && to.has(Caps::OWNER) {
            attrs.uid = st.uid;
            attrs.gid = st.gid;
        }
        attrs
    }

    /// The note for a folder the job made that is open to more than its
    /// owner while it is filled (`Dir::mkdir_private`).
    fn note_open(&self, open: Option<Error>, path: &Text) {
        if let Some(e) = open {
            self.job.log(LogKind::Note, "attrs", path, e.errno, Some(e.code.as_str()));
        }
    }

    /// The mode of a new folder in `dir`, a folder of `scheme` that the job
    /// made; with the note for what the look left there
    /// (`Dir::new_folder_mode`).
    fn mode_of_new(&self, dir: &dyn Dir, scheme: &str) -> Option<u32> {
        let (mode, left) = dir.new_folder_mode();
        if let Some(e) = left {
            let path = location_text(scheme, e.path.as_ref().unwrap_or(dir.path()));
            self.job.log(LogKind::Note, e.code.as_str(), &path, e.errno, Some("a folder made to find a mode out stays under this name; new folders are for their owner alone from now on"));
        }
        mode
    }

    // ---- sources ----------------------------------------------------------------

    /// The sources of the job.
    fn sources(&self) -> impl Iterator<Item = (&'a Location, &'a Allowed)> + use<'a> {
        self.job.spec.sources.iter().zip(&self.job.through.sources)
    }

    /// The folder a source is in, held open, and the source's name. None:
    /// the source was left out. `away`: the links that may be passed on the
    /// way to it. `write`: the source will be changed.
    fn open_source(&mut self, (loc, away): (&Location, &Allowed), write: bool) -> Result<Option<(Box<dyn Dir>, Text)>> {
        self.away = away.clone();
        let text = loc.to_text();
        self.src_scheme = loc.scheme.clone();
        self.job.update(|c| c.come_to(&text));
        self.guarded(&text, |run| {
            let parent = loc
                .parent()
                .filter(|_| !loc.is_root())
                .ok_or_else(|| Error::new(Code::InvalidArgument).with_path(&text).with_detail("a root is no entry of a folder"))?;
            Ok((run.folder(&parent, write)?, loc.name()))
        })
    }

    /// Opens the folder `loc` for this job (see the field `away`).
    fn reach(&self, loc: &Location) -> Result<Box<dyn Dir>> {
        self.reach_by(loc, &self.away)
    }

    fn reach_by(&self, loc: &Location, away: &Allowed) -> Result<Box<dyn Dir>> {
        let (provider, path) = self.job.shared().resolve(loc)?;
        open_dir_checked(&provider, &path, away, &self.ctl)
    }

    /// Notes for the panels that the source `loc` is gone, when it is.
    fn went(&mut self, loc: &Location, dir: &dyn Dir, name: &Text) {
        if self.job.through.panels.is_empty() {
            return;
        }
        // (a job that was stopped just now has done this one)
        if dir.stat(name, false, &Control::new()).is_err_and(|e| e.code == Code::NotFound) {
            self.did.gone.insert(loc.to_text());
        }
    }

    /// Adds what is below the entry `name` of `dir` to the totals. What
    /// cannot be read is left to the real pass, which reports it.
    fn count(&mut self, dir: &dyn Dir, name: &Text, listed: Option<&Entry>, seen: &mut Vec<(u64, u64)>, depth: u32) -> Result<()> {
        self.job.checkpoint()?;
        let follow = self.o().follow_links && self.job.spec.kind == Kind::Copy;
        let entry = match listed {
            Some(e) if e.stat.is_some() && !(follow && e.is_link()) => e.clone(),
            _ => match dir.stat(name, follow, &self.ctl) {
                Ok(e) => e,
                Err(e) if e.code == Code::Cancelled => return Err(e),
                Err(_) => return Ok(()),
            },
        };
        if !entry.is_dir() || (entry.is_link() && !follow) {
            let size = if entry.is_link() && !follow { 0 } else { size_of(&entry) };
            self.job.update(|c| {
                c.files_total = Some(c.files_total.unwrap_or(0).saturating_add(1));
                c.bytes_total = Some(c.bytes_total.unwrap_or(0).saturating_add(size));
            });
            return Ok(());
        }
        if follow && dir.untrusted() {
            // links to folders can make a small archive endless, and a
            // server shows no loop
            self.taken += 1;
        }
        if depth >= MAX_DEPTH || self.taken > most_taken(&self.job.spec) {
            return Ok(());
        }
        // (what the job will not touch is not counted, nor listed)
        let dev = entry.stat.as_ref().and_then(|s| s.dev);
        if depth > 0 && self.other_mount(dir, name, dev, None, false).is_some() {
            return Ok(());
        }
        let Ok(sub) = dir.open_dir(name, follow, &self.ctl) else { return Ok(()) };
        let id = sub.identity();
        if depth > 0 && self.other_mount(dir, name, id.map(|id| id.0), Some(&*sub), false).is_some() {
            return Ok(());
        }
        if id.is_some_and(|id| seen.contains(&id)) {
            return Ok(());
        }
        let entries = match list_all(&*sub, &self.ctl) {
            Ok(entries) => entries,
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(_) => return Ok(()),
        };
        // one update for the files of this folder
        let (mut files, mut bytes) = (0u64, 0u64);
        if let Some(id) = id {
            seen.push(id);
        }
        let mut result = Ok(());
        for e in &entries {
            if !e.is_dir() && e.stat.is_some() && !(follow && e.is_link()) {
                files += 1;
                bytes = bytes.saturating_add(if e.is_link() { 0 } else { size_of(e) });
                continue;
            }
            result = self.count(&*sub, &e.name, Some(e), seen, depth + 1);
            if result.is_err() {
                break;
            }
        }
        if id.is_some() {
            seen.pop();
        }
        self.job.update(|c| {
            c.files_total = Some(c.files_total.unwrap_or(0).saturating_add(files));
            c.bytes_total = Some(c.bytes_total.unwrap_or(0).saturating_add(bytes));
        });
        result
    }

    fn count_sources<'s>(&mut self, sources: impl Iterator<Item = (&'s Location, &'s Allowed)>) -> Result<()> {
        self.job.update(|c| c.counting = true);
        let mut last = None;
        for (loc, away) in sources {
            let Some(dir) = self.look_into(&mut last, loc, away) else { continue };
            // (what the job will not touch: `keeps_mounts`)
            if self.spares_mounts(dir) {
                self.mounts.refresh();
                if mount_inside(&self.mounts, dir, &loc.name(), &self.ctl).is_some() {
                    continue;
                }
            }
            self.count(dir, &loc.name(), None, &mut Vec::new(), 0)?;
        }
        self.job.update(|c| {
            c.files_total.get_or_insert(0);
            c.bytes_total.get_or_insert(0);
            c.counting = false;
        });
        Ok(())
    }

    /// `count_sources` for a move into `ddir`: how each source is in the
    /// totals now (module text, "The totals of a move").
    fn count_ahead(&mut self, sources: &Sources, ddir: &dyn Dir) -> Result<Vec<Ahead>> {
        self.job.update(|c| c.counting = true);
        let mut table = Away::new();
        let mut last = None;
        let mut out = Vec::with_capacity(sources.len());
        for (loc, away) in sources {
            self.job.checkpoint()?;
            let ahead = if is_elsewhere(loc, away, &mut table) {
                self.job.update(|c| c.files_total = Some(c.files_total.unwrap_or(0).saturating_add(1)));
                Ahead::Later
            } else {
                self.look_ahead(self.look_into(&mut last, loc, away), loc, ddir)?
            };
            out.push(ahead);
        }
        self.open_ends = out.iter().filter(|ahead| **ahead == Ahead::Later).count();
        let open = self.open_ends > 0;
        self.job.update(|c| c.counting = open);
        Ok(out)
    }

    /// Puts the source `loc` of a move, which is in `dir`, into the totals.
    fn look_ahead(&mut self, dir: Option<&dyn Dir>, loc: &Location, ddir: &dyn Dir) -> Result<Ahead> {
        let Some(dir) = dir else { return Ok(Ahead::Unseen) };
        let name = loc.name();
        let entry = match dir.stat(&name, false, &self.ctl) {
            Ok(entry) => entry,
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(_) => return Ok(Ahead::Unseen),
        };
        // (what the job will not touch: `keeps_mounts`)
        if self.spares_mounts(dir) {
            self.mounts.refresh();
            if mount_inside(&self.mounts, dir, &name, &self.ctl).is_some() {
                return Ok(Ahead::Unseen);
            }
        }
        let folder = is_real_folder(&entry);
        let ahead = if folder { self.goes_as(loc, dir, &entry, ddir)? } else { Ahead::One };
        if ahead == Ahead::All {
            self.count(dir, &name, Some(&entry), &mut Vec::new(), 0)?;
        } else {
            let size = if folder || entry.is_link() { 0 } else { size_of(&entry) };
            self.job.update(|c| {
                c.files_total = Some(c.files_total.unwrap_or(0).saturating_add(1));
                c.bytes_total = Some(c.bytes_total.unwrap_or(0).saturating_add(size));
            });
        }
        Ok(ahead)
    }

    /// Is the folder `loc`, the `entry` of `dir`, renamed into `ddir` as one
    /// entry, or is each file in it an entry of the job?
    fn goes_as(&self, loc: &Location, dir: &dyn Dir, entry: &Entry, ddir: &dyn Dir) -> Result<Ahead> {
        let Some(dest) = &self.job.spec.destination else { return Ok(Ahead::Later) };
        if loc.scheme != dest.scheme {
            return Ok(Ahead::All);
        }
        if dir.in_archive() {
            // (its numbers are those of one opening of the archive)
            if loc.nested_parts().map(|(file, _)| file) != dest.nested_parts().map(|(file, _)| file) {
                return Ok(Ahead::All);
            }
        } else {
            match dir.identity().zip(ddir.identity()) {
                None => return Ok(Ahead::Later),
                Some((from, to)) if from.0 != to.0 => return Ok(Ahead::All),
                Some(_) => {}
            }
        }
        // on one volume: only a folder that is there and is another one keeps
        // it from being renamed
        let name = self.o().name.clone().unwrap_or_else(|| loc.name());
        let there = match stat_opt(ddir, &name, &self.ctl) {
            Err(e) if e.code == Code::Cancelled => return Err(e),
            there => there.ok().flatten(),
        };
        let merges = there.filter(is_real_folder).is_some_and(|there| {
            if dir.in_archive() {
                dest.join(&name).is_ok_and(|at| at != *loc)
            } else {
                identity_of(&there).zip(identity_of(entry)).is_some_and(|(there, own)| there != own)
            }
        });
        Ok(if merges { Ahead::All } else { Ahead::One })
    }

    /// The source of a move in hand is in the totals as what it is.
    fn is_counted(&mut self) {
        if std::mem::replace(&mut self.ahead, Ahead::One) == Ahead::Later {
            self.open_ends = self.open_ends.saturating_sub(1);
            let open = self.open_ends > 0;
            self.job.update(|c| c.counting = open);
        }
    }

    /// The name of the entry in hand is settled: it goes to `dpath`.
    fn goes_to(&self, dpath: &Text) {
        self.job.update(|c| c.target = dpath.clone());
    }

    /// The folder the source `loc` is in, for a look before the work.
    /// `last` keeps it: thousands of sources are mostly in one folder, and
    /// to open it for each of them is most of the time such a look takes.
    fn look_into<'d>(&self, last: &'d mut Option<LookedInto>, loc: &Location, away: &Allowed) -> Option<&'d dyn Dir> {
        let parent = loc.parent().filter(|_| !loc.is_root())?;
        if last.as_ref().is_none_or(|(at, by, _)| *at != parent || by != away) {
            *last = None;
            let dir = self.reach_by(&parent, away).ok()?;
            *last = Some((parent, away.clone(), dir));
        }
        last.as_ref().map(|(_, _, dir)| &**dir)
    }

    // ---- copy and move ----------------------------------------------------------

    fn transfer(&mut self, moving: bool) -> Result<()> {
        let job = self.job;
        let Some(dest) = job.spec.destination.as_ref() else {
            return Err(Error::new(Code::InvalidArgument).with_detail("no destination"));
        };
        self.dst_scheme = dest.scheme.clone();
        let ddir = self.folder(dest, true)?;
        self.late = !self.batches.is_empty();
        // what the destination and the folders above it are, for "a folder
        // into itself": by the path that was given, and as the system has
        // them (a destination reached through a link is below other folders
        // than its path says)
        let mut above = Some(dest.clone());
        while let Some(loc) = above {
            if let Ok(dir) = self.reach(&loc) {
                if let Some(id) = dir.identity() {
                    self.chain.push(id);
                }
            }
            // out of an archive into the folder it is in: that one may well be
            // packed into the archive
            above = loc.parent().filter(|up| up.scheme == loc.scheme && !loc.is_root());
        }
        self.chain.extend(ddir.above());
        if let Some(id) = ddir.identity() {
            self.chain.push(id);
        }
        self.fill(&*ddir, moving)
    }

    /// Everything into the open folder `ddir`.
    fn fill(&mut self, ddir: &dyn Dir, moving: bool) -> Result<()> {
        let job = self.job;
        let sources = self.expanded()?;
        self.may_unpack(&sources)?;
        if !moving && self.o().count {
            self.count_sources(sources.iter().map(|(loc, away)| (loc, away)))?;
            self.taken = 0;
        }
        let ahead = if moving && self.o().count { self.count_ahead(&sources, ddir)? } else { Vec::new() };
        self.made.push(Made::default());
        for (at, (loc, away)) in sources.iter().enumerate() {
            job.checkpoint()?;
            self.is_counted();
            self.ahead = ahead.get(at).copied().unwrap_or(Ahead::Unseen);
            let Some((sdir, name)) = self.open_source((loc, away), moving)? else { continue };
            if moving && self.keeps_mounts(&*sdir, &name)? {
                continue;
            }
            if moving && self.o().count && self.ahead == Ahead::Unseen {
                self.job.update(|c| c.files_total = Some(c.files_total.unwrap_or(0).saturating_add(1)));
            }
            let dname = self.o().name.clone().unwrap_or_else(|| name.clone());
            let out = self.entry(&*sdir, &name, None, ddir, dname, moving, &mut Vec::new(), 0)?;
            if moving && out == Out::Done {
                self.went(loc, &*sdir, &name);
            }
        }
        self.is_counted();
        Ok(())
    }

    // ---- archives ---------------------------------------------------------------

    /// Opens a folder for this job. `write`: things in it will be changed;
    /// where that is done for a whole place at once, the job changes it in
    /// a batch, and from then on sees it as the batch has left it.
    fn folder(&mut self, loc: &Location, write: bool) -> Result<Box<dyn Dir>> {
        let (provider, path) = self.job.shared().resolve(loc)?;
        for (scheme, batch) in &self.batches {
            if *scheme == loc.scheme {
                if let Some(dir) = batch.open_dir(&path, &self.ctl)? {
                    // (the archive was opened for another source: this one
                    // comes to it by its own way, or not at all)
                    if self.away != self.job.spec.options.away || !self.job.through.panels.is_empty() {
                        provider.stat_checked(&path, false, &self.away, &self.ctl).or_else(|e| match e.leads_away() {
                            true => Err(e),
                            false => Ok(Entry { name: Text::new(), flags: 0, stat: None }),
                        })?;
                    }
                    return Ok(dir);
                }
            }
        }
        if write {
            if let Some(batch) = provider.batch_checked(&path, &self.away, &self.ctl)? {
                let dir = batch.open_dir(&path, &self.ctl)?.ok_or_else(|| Error::new(Code::NotFound).with_path(&loc.to_text()))?;
                self.batches.push((loc.scheme.clone(), batch));
                return Ok(dir);
            }
        }
        self.reach(loc)
    }

    /// The end of a job that did not fail.
    fn finish(&mut self) -> Result<()> {
        self.commit()?;
        if !self.moved.is_empty() {
            self.remove_moved()?;
            self.commit()?;
        }
        Ok(())
    }

    /// Writes the archives that were changed.
    fn commit(&mut self) -> Result<()> {
        let job = self.job;
        for (_, batch) in std::mem::take(&mut self.batches) {
            if !batch.changed() {
                continue;
            }
            job.checkpoint()?;
            job.seam("archive", &Text::new());
            batch.commit(&mut |step| {
                match step {
                    Step::Total(n) => job.update(|c| c.bytes_total = c.bytes_total.map(|t| t.saturating_add(n))),
                    Step::Bytes(n) => {
                        job.checkpoint()?;
                        if n > 0 {
                            job.update(|c| c.bytes_done = c.bytes_done.saturating_add(n));
                            job.seam("archived", &Text::new());
                        }
                    }
                    Step::Unmarked(e) => {
                        job.update(|c| c.errors += 1);
                        job.log(LogKind::Error, NO_MARK, &e.path.unwrap_or_default(), e.errno, e.detail.as_deref());
                    }
                }
                Ok(())
            })?;
        }
        Ok(())
    }

    /// The sources, with an archive's own folder as what is in it.
    fn expanded(&mut self) -> Result<Sources> {
        let job = self.job;
        let mut out = Vec::new();
        for (loc, away) in self.sources() {
            if !(loc.is_nested() && loc.is_root()) {
                out.push((loc.clone(), away.clone()));
                continue;
            }
            self.away = away.clone();
            if self.o().name.is_some() {
                return Err(Error::new(Code::InvalidArgument).with_detail("a new name is for one entry"));
            }
            let text = loc.to_text();
            self.src_scheme = loc.scheme.clone();
            let found = self.guarded(&text, |run| {
                let (provider, path) = job.shared().resolve(loc)?;
                let facts = provider.archive_checked(std::slice::from_ref(&path), false, &run.away, &run.ctl)?.unwrap_or_default();
                Ok((facts, list_all(&*run.reach(loc)?, &run.ctl)?))
            })?;
            let Some((facts, entries)) = found else { continue };
            for (name, code) in &facts.left_out {
                job.log(LogKind::Error, code, if name.is_empty() { &text } else { name }, 0, Some("left out of the archive"));
            }
            // the archive keeps the first of those names and the number
            // of all: the rest are errors without a line
            job.log_counted(LogKind::Error, facts.left_out_count.saturating_sub(facts.left_out.len() as u64));
            job.update(|c| c.errors += facts.left_out_count);
            for entry in &entries {
                out.push((loc.join(&entry.name)?, away.clone()));
            }
        }
        Ok(out)
    }

    /// Is the entry `name` of `dir` an archive the job writes, or its part file?
    fn is_output(&self, dir: &dyn Dir, name: &Text, id: Option<(u64, u64)>) -> bool {
        self.batches.iter().any(|(_, b)| b.is_output(dir, name, id))
    }

    /// Looks at what the sources in archives say they unpack to (module
    /// text, "Archives").
    fn may_unpack(&mut self, sources: &Sources) -> Result<()> {
        let into = self.job.spec.destination.as_ref().and_then(Location::nested_parts).map(|(file, _)| file);
        let (mut bytes, mut much) = (0u64, None);
        let (mut much_bytes, mut much_packed) = (0u64, 0u64);
        let follow = self.o().follow_links && self.job.spec.kind != Kind::Move;
        // the sources of each archive together: they may share bytes in it
        let mut archives: Vec<(Location, Arc<dyn Provider>, Vec<Text>, &Location, &Allowed)> = Vec::new();
        let mut last = None;
        for (loc, away) in sources {
            let Some((file, _)) = loc.nested_parts() else { continue };
            self.job.checkpoint()?;
            if Some(&file) == into.as_ref() {
                continue;
            }
            // what cannot be read is reported when its turn comes
            let Ok((provider, path)) = self.job.shared().resolve(loc) else { continue };
            let Some(dir) = self.look_into(&mut last, loc, away) else { continue };
            match dir.stat(&loc.name(), follow, &self.ctl) {
                // a link that is taken as a link has no bytes
                Ok(e) if follow || !e.is_link() => {}
                _ => continue,
            }
            match archives.iter_mut().rev().find(|a| a.0 == file && a.4 == away) {
                Some(a) => a.2.push(path),
                None => archives.push((file, provider, vec![path], loc, away)),
            }
        }
        for (_, provider, paths, loc, away) in archives {
            self.job.checkpoint()?;
            let Ok(Some(facts)) = provider.archive_checked(&paths, follow, away, &self.ctl) else { continue };
            bytes = bytes.saturating_add(facts.bytes);
            if facts.bytes / archive::RATIO > facts.packed {
                much_bytes = much_bytes.saturating_add(facts.bytes);
                much_packed = much_packed.saturating_add(facts.packed);
                much.get_or_insert(loc.to_text());
            }
        }
        if bytes > self.o().max_unpacked {
            return Err(self.too_much(&much.or_else(|| sources.first().map(|(loc, _)| loc.to_text())).unwrap_or_default()));
        }
        let Some(path) = much.filter(|_| much_bytes > archive::RATIO_FROM) else { return Ok(()) };
        match self.o().ratio {
            OnRatio::Continue => Ok(()),
            OnRatio::Cancel => Err(Error::new(Code::Other(RATIO)).with_path(&path)),
            OnRatio::Ask => {
                let mut q = Question::new("unpack", RATIO, &path);
                q.src_size = Some(much_packed);
                q.dst_size = Some(much_bytes);
                // the other answer ends the job
                self.job.ask(q).map(drop)
            }
        }
    }

    fn too_much(&self, path: &Text) -> Error {
        Error::new(Code::Limit).with_path(path).with_detail(format!("the archive unpacks to more than {} bytes", self.o().max_unpacked))
    }

    /// Removes the sources that were moved into an archive, now that it is
    /// written: each one only when it is what was read.
    fn remove_moved(&mut self) -> Result<()> {
        let job = self.job;
        for (loc, away) in self.sources() {
            self.away = away.clone();
            for loc in if loc.is_nested() && loc.is_root() { self.inside(loc)? } else { vec![loc.clone()] } {
                job.checkpoint()?;
                if let Some((dir, name)) = self.open_source((&loc, away), true)? {
                    if self.remove_one(&*dir, &name, 0)? {
                        self.went(&loc, &*dir, &name);
                    }
                }
            }
        }
        Ok(())
    }

    fn inside(&mut self, loc: &Location) -> Result<Vec<Location>> {
        let dir = self.folder(loc, true)?;
        list_all(&*dir, &self.ctl)?.iter().map(|e| loc.join(&e.name)).collect()
    }

    /// True when nothing is left of the entry.
    fn remove_one(&mut self, dir: &dyn Dir, name: &Text, depth: u32) -> Result<bool> {
        self.job.checkpoint()?;
        let path = self.src_text(dir, name);
        let entry = match dir.stat(name, false, &self.ctl) {
            Ok(entry) => entry,
            Err(e) if e.code == Code::NotFound => return Ok(true),
            Err(e) => match self.on_error(e, &path)? {
                Decision::Retry => return self.remove_one(dir, name, depth),
                Decision::Skip => return Ok(false),
            },
        };
        if is_real_folder(&entry) {
            if depth >= MAX_DEPTH {
                return Ok(false);
            }
            let Some(sub) = self.guarded(&path, |run| dir.open_dir(name, false, &run.ctl))? else { return Ok(false) };
            let Some(entries) = self.guarded(&path, |run| list_all(&*sub, &run.ctl))? else { return Ok(false) };
            let mut all = true;
            for e in entries {
                all &= self.remove_one(&*sub, &e.name, depth + 1)?;
            }
            drop(sub);
            if !all || self.moved.get(&path) != Some(&None) {
                return Ok(false);
            }
            return Ok(self.guarded(&path, |run| dir.rmdir(name, &run.ctl))?.is_some());
        }
        let Some(Some(read)) = self.moved.get(&path) else { return Ok(false) };
        if entry.stat.as_ref().map(Facts::of).as_ref() != Some(read) {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, CHANGED, &path, 0, Some("the source is not what was packed; it stays"));
            return Ok(false);
        }
        Ok(self.drop_source(dir, name, &path, entry.stat.as_ref())? == Some(true))
    }

    fn pack(&mut self) -> Result<()> {
        let job = self.job;
        let Some(dest) = job.spec.destination.as_ref() else {
            return Err(Error::new(Code::InvalidArgument).with_detail("no destination"));
        };
        let format = pack_format(&job.spec, dest)?;
        let up = dest.parent().ok_or_else(|| Error::new(Code::InvalidArgument).with_path(&dest.to_text()))?;
        self.dst_scheme = dest.scheme.clone();
        let folder = self.folder(&up, false)?;
        let from = job.spec.sources.first().map(Location::to_text).unwrap_or_default();
        // for the look at a file that has the name: nothing is known yet of
        // the new one
        let new = Entry { name: dest.name(), flags: 0, stat: None };
        let mut name = dest.name();
        let old = loop {
            job.checkpoint()?;
            let Some(good) = self.good_name(&from, &*folder, name)? else { return Ok(()) };
            name = good;
            let Some(there) = stat_opt(&*folder, &name, &self.ctl)? else { break None };
            let path = self.dst_text(&*folder, &name);
            match self.conflict(&from, &path, &new, &there, &*folder, &name, false)? {
                Conflict::Overwrite => break Some(there.stat.filter(|_| there.flags & LINK == 0).unwrap_or_default()),
                Conflict::Rename(other) => name = other,
                Conflict::Left => return Ok(()),
                _ => {
                    job.update(|c| c.skipped += 1);
                    return Ok(());
                }
            }
        };
        self.kept.remove("exists");
        let file = up.join(&name)?;
        self.goes_to(&file.to_text());
        let batch = archive::pack(folder, &file, format, self.o().level, old)?;
        let root = archive::enter(&file, format);
        let ddir = batch.open_dir(&root.path, &self.ctl)?.ok_or_else(|| Error::new(Code::NotFound).with_path(&root.path))?;
        self.dst_scheme = root.scheme.clone();
        self.batches.push((root.scheme, batch));
        self.fill(&*ddir, false)?;
        // no archive without anything in it because the user was not asked
        // yet: the job is to be given the pair and run again
        match self.left_away.take() {
            Some(e) if list_all(&*ddir, &self.ctl)?.is_empty() => Err(e),
            _ => Ok(()),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn entry(
        &mut self,
        sdir: &dyn Dir,
        name: &Text,
        listed: Option<Entry>,
        ddir: &dyn Dir,
        dname: Text,
        moving: bool,
        stack: &mut Vec<(u64, u64)>,
        depth: u32,
    ) -> Result<Out> {
        self.job.checkpoint()?;
        let spath = self.src_text(sdir, name);
        self.job.update(|c| c.come_to(&spath));
        // only a copy follows a link: a move that did would take what the
        // link points to away from where it is
        let mut follow = self.o().follow_links && !moving;
        let entry = match listed {
            Some(e) if e.stat.is_some() && !(follow && e.is_link()) => e,
            _ => {
                // a link that leads away and has no pair is not followed: it
                // is taken as the link it is (module text, "Links that lead
                // away")
                let mut away = None;
                let found = self.guarded(&spath, |run| match sdir.stat(name, follow, &run.ctl) {
                    Err(e) if follow && e.leads_away() => {
                        away = Some(e);
                        sdir.stat(name, false, &run.ctl)
                    }
                    other => other,
                })?;
                let Some(e) = found else { return Ok(Out::Left) };
                if let Some(why) = away.filter(|_| e.is_link()) {
                    // (the link is there, what it leads to was left out)
                    self.leave_for(&why.with_detail("copied as a link"), &spath);
                    follow = false;
                }
                e
            }
        };
        if !self.batches.is_empty() {
            // a listing does not always say what a file is: a part file is
            // asked, any other when it is opened (`copy_file`)
            let part = || name.to_string_lossy().contains(PART_SUFFIX).then(|| sdir.stat(name, false, &self.ctl).ok()).flatten();
            if self.is_output(sdir, name, identity_of(&entry).or_else(|| part().as_ref().and_then(identity_of))) {
                return Ok(self.leave(INTO_ITSELF, &spath));
            }
        }
        if follow && sdir.untrusted() {
            self.taken += 1;
            if self.taken > most_taken(&self.job.spec) {
                self.fatal = true;
                let whose = if sdir.in_archive() { "the links of the archive lead" } else { "the links lead" };
                return Err(Error::new(Code::Limit).with_path(&spath).with_detail(format!("{whose} to too many entries")));
            }
        }
        if (self.o().replaces.is_some() || self.o().free) && (depth > 0 || entry.is_dir() || entry.flags & SPECIAL != 0 || (entry.is_link() && !follow)) {
            self.fatal = true;
            return Err(Error::new(Code::InvalidArgument).with_path(&spath).with_detail("replaces is for a copy of one file"));
        }
        if entry.is_link() && !follow {
            self.link_entry(sdir, name, &entry, ddir, dname, moving, depth)
        } else if entry.is_dir() {
            self.dir_entry(sdir, name, &entry, ddir, dname, moving, stack, depth)
        } else if entry.flags & SPECIAL != 0 {
            Ok(self.leave(SPECIAL_FILE, &spath))
        } else {
            self.file_entry(sdir, name, &entry, ddir, dname, moving, depth == 0)
        }
    }

    /// `top`: the entry is a source of the job itself (a move that did not
    /// count its bytes before does it here).
    #[allow(clippy::too_many_arguments)]
    fn file_entry(&mut self, sdir: &dyn Dir, name: &Text, entry: &Entry, ddir: &dyn Dir, dname: Text, moving: bool, top: bool) -> Result<Out> {
        let spath = self.src_text(sdir, name);
        let mut dname = dname;
        let mut looks = 0;
        let mut again = 0;
        self.seen = None;
        loop {
            self.job.checkpoint()?;
            let Some(good) = self.good_name(&spath, ddir, dname)? else { return Ok(Out::Left) };
            dname = good;
            let dpath = self.dst_text(ddir, &dname);
            let existing = match stat_opt(ddir, &dname, &self.ctl) {
                Ok(found) => found,
                Err(e) => match self.on_name_error(e, &dpath, &spath, ddir)? {
                    Next::Retry => continue,
                    Next::Name(other) => {
                        dname = other;
                        continue;
                    }
                    Next::Skip => return Ok(Out::Left),
                },
            };
            let mut mode = WriteMode::Create;
            let mut from = 0u64;
            let mut base = 0u64;
            let mut expect = None;
            if let Some(want) = self.replaces() {
                if let Err(e) = self.is_target(ddir, &dname, existing.as_ref(), want) {
                    match self.on_error(e, &dpath)? {
                        Decision::Retry => continue,
                        Decision::Skip => return Ok(Out::Left),
                    }
                }
                mode = WriteMode::Replace;
            } else if self.needs_free() && existing.is_some() && self.clears.is_none() {
                match self.on_error(Error::new(Code::Exists).with_path(&dpath), &dpath)? {
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(Out::Left),
                }
            } else if let Some(there) = existing.as_ref().filter(|_| self.clears.is_none()) {
                match self.same(sdir, name, entry, ddir, &dname, there) {
                    Same::No => {}
                    Same::Skip => return Ok(self.leave(SAME_FILE, &spath)),
                    Same::Untold => return Ok(self.leave_for(&untold(), &spath)),
                    Same::Rename(is_one) => {
                        return match self.guarded(&spath, |run| Self::respell(sdir, name, ddir, &dname, is_one, &run.ctl))? {
                            Some(()) => {
                                self.note_made(&dname, identity_of(there));
                                self.job.update(|c| c.files_done += 1);
                                Ok(Out::Done)
                            }
                            None => Ok(Out::Left),
                        };
                    }
                    Same::DropSource => {
                        return match self.guarded(&spath, |run| sdir.remove(name, &run.ctl))? {
                            Some(()) => {
                                self.job.update(|c| c.files_done += 1);
                                Ok(Out::Done)
                            }
                            None => Ok(Out::Left),
                        };
                    }
                }
                let files = !there.is_dir() && !there.is_link() && there.flags & SPECIAL == 0;
                match self.conflict(&spath, &dpath, entry, there, ddir, &dname, files)? {
                    Conflict::Skip => {
                        self.job.update(|c| c.skipped += 1);
                        return Ok(Out::Left);
                    }
                    Conflict::Left => return Ok(Out::Left),
                    Conflict::Rename(other) => {
                        dname = other;
                        continue;
                    }
                    Conflict::Overwrite if moving && hearsay(sdir, ddir) && alike(entry, there) => {
                        return Ok(self.leave_for(&may_be_itself("the size and the time"), &spath));
                    }
                    Conflict::Overwrite => mode = WriteMode::Replace,
                    how @ (Conflict::Append | Conflict::Resume) => {
                        mode = WriteMode::Append;
                        base = size_of(there);
                        if matches!(how, Conflict::Resume) {
                            from = base;
                        }
                        expect = Some(Expected::of(&there.stat.clone().unwrap_or_default()));
                        // the bytes go into the file itself: whether it is the
                        // source is asked before the first one (module text)
                        let told = identity_of(entry).zip(identity_of(there)).is_some_and(|(s, d)| s.0 == d.0);
                        let one = if told { Some(false) } else { self.same_folder(sdir, ddir) };
                        match one.filter(|one| *one || !(moving && hearsay(sdir, ddir))) {
                            Some(true) if *name == dname || !self.both_listed(sdir, name, &dname) => return Ok(self.leave(SAME_FILE, &spath)),
                            None if size_of(entry) == base => return Ok(self.leave_for(&untold(), &spath)),
                            _ => {}
                        }
                    }
                }
            }
            self.goes_to(&dpath);
            let late = top && matches!(self.ahead, Ahead::Unseen | Ahead::Later);
            if moving && mode != WriteMode::Append {
                match sdir.rename_to(name, ddir, &dname, mode == WriteMode::Replace, &self.ctl) {
                    Ok(()) => {
                        let size = size_of(entry);
                        self.note_made(&dname, identity_of(entry));
                        self.job.update(|c| {
                            c.files_done += 1;
                            c.bytes_done = c.bytes_done.saturating_add(size);
                            if late {
                                c.bytes_total = c.bytes_total.map(|t| t.saturating_add(size));
                            }
                        });
                        return Ok(Out::Done);
                    }
                    // another volume, another provider: copy, then remove
                    Err(e) if matches!(e.code, Code::CrossDevice | Code::Unsupported) => {}
                    // somebody took the name just now: decide again
                    Err(e) if mode == WriteMode::Create && again < DECIDE_AGAIN && Self::name_taken(&e, ddir, &dname) => {
                        again += 1;
                        continue;
                    }
                    Err(e) => match self.on_name_error(e, &spath, &spath, ddir)? {
                        Next::Retry => continue,
                        Next::Name(other) => {
                            dname = other;
                            continue;
                        }
                        Next::Skip => return Ok(Out::Left),
                    },
                }
                if late {
                    let size = size_of(entry);
                    self.job.update(|c| c.bytes_total = Some(c.bytes_total.unwrap_or(0).saturating_add(size)));
                    self.is_counted();
                }
            }
            let copied = self.copy_file(sdir, name, entry, ddir, &dname, mode, from, base, expect, moving);
            self.job.update(|c| c.put_down());
            match copied {
                Ok(out) => return Ok(out),
                // the name was taken since the look: decide again. An
                // `exists` about any other name is an error like any other.
                Err(e) if mode == WriteMode::Create && again < DECIDE_AGAIN && Self::name_taken(&e, ddir, &dname) => {
                    again += 1;
                    continue;
                }
                // not the file that was asked about: look again, ask again
                Err(e) if std::mem::take(&mut self.look_again) && looks < 3 => {
                    looks += 1;
                    self.job.log(LogKind::Note, CHANGED, &dpath, e.errno, e.detail.as_deref());
                    continue;
                }
                Err(e) => match self.on_name_error(e, &spath, &spath, ddir)? {
                    Next::Retry => continue,
                    Next::Name(other) => {
                        dname = other;
                        continue;
                    }
                    Next::Skip => return Ok(Out::Left),
                },
            }
        }
    }

    /// Is `there`, what has the name `dname`, the entry a job with `replaces`
    /// is to replace? On this machine the writer asks once more, of what it
    /// takes away.
    fn is_target(&self, ddir: &dyn Dir, dname: &Text, there: Option<&Entry>, want: &Target) -> Result<()> {
        let changed = |why: &str| Err(Error::new(Code::Other(CHANGED)).with_path(&ddir.child_path(dname)).with_detail(why));
        let Some(there) = there else { return changed("the file is gone") };
        if is_real_folder(there) {
            return changed("a folder has the name");
        }
        let link = if there.is_link() { Some(ddir.read_link(dname, &self.ctl)?.0) } else { None };
        if !want.is_still(&Target::of(there.stat.as_ref().unwrap_or(&Stat::default()), link)) {
            return changed("it is not what was looked at");
        }
        Ok(())
    }

    /// The file `name` on a server, which is to go when it was copied: what it is
    /// now, when that is what the listing said (module text, "What a move removes").
    fn look_at_source(&mut self, sdir: &dyn Dir, name: &Text, entry: &Entry) -> Result<Option<Stat>> {
        sdir.check_place(&self.ctl)?;
        let now = sdir.stat(name, false, &self.ctl)?.stat;
        let again = self.seen.clone();
        let times = again.is_some() || sdir.lists_times();
        if let Some((was, is)) = again.as_ref().or(entry.stat.as_ref()).zip(now.as_ref()) {
            let other = |was: Option<i128>, is: Option<i128>| was.zip(is).is_some_and(|(was, is)| was != is);
            if other(was.size.map(i128::from), is.size.map(i128::from)) || (times && other(was.mtime_ns, is.mtime_ns)) {
                self.seen = now;
                return Err(Error::new(Code::Other(CHANGED)).with_path(&sdir.child_path(name)).with_detail("it is not what the listing said"));
            }
        }
        Ok(now)
    }

    /// Copies the bytes of one file and gives the new file its name. A
    /// move removes the source after that, when the sizes agree.
    #[allow(clippy::too_many_arguments)]
    fn copy_file(
        &mut self,
        sdir: &dyn Dir,
        name: &Text,
        entry: &Entry,
        ddir: &dyn Dir,
        dname: &Text,
        mode: WriteMode,
        from: u64,
        base: u64,
        expect: Option<Expected>,
        moving: bool,
    ) -> Result<Out> {
        let o = self.o();
        self.look_again = false;
        let spath = self.src_text(sdir, name);
        let dpath = self.dst_text(ddir, dname);
        self.job.seam("file", &spath);
        // (a sync follows what the compare followed, and nothing else)
        let follow = self.source.as_ref().map_or(o.follow_links && !moving, |was| was.is_followed());
        // what a server tells of a source that is to go: asked the same way as
        // when it goes (`remove_read`)
        let looked = if moving && sdir.untrusted() && !sdir.in_archive() { self.look_at_source(sdir, name, entry)? } else { None };
        let mut reader = match sdir.open_read(name, follow, &self.ctl) {
            Ok(reader) => reader,
            Err(e) => return Err(self.not_the_source(sdir, name, e)),
        };
        if let Some(was) = &self.source {
            // the file that is open: its name can stand for another one by now
            if !syncing::is_source(was, &*reader, sdir) {
                return Err(syncing::other_source(&sdir.child_path(name)));
            }
        }
        let size = reader.size();
        if size.is_some_and(|s| from > s) {
            return Err(Error::new(Code::Other(CHANGED)).with_path(&dpath).with_detail("the destination is longer than the source"));
        }
        // what was opened, not what the listing showed (module text)
        let opened = reader.stat().or_else(|| entry.stat.clone());
        if self.is_output(sdir, name, opened.as_ref().and_then(|s| Some((s.dev?, s.ino?)))) {
            return Ok(self.leave(INTO_ITSELF, &spath));
        }
        let unix_mode = opened.as_ref().and_then(|s| s.mode).map(|m| m & if cuts_mode(sdir, ddir) { 0o755 } else { 0o777 });
        let all = self.kept_attrs(opened.as_ref(), sdir, ddir);
        let options = WriteOptions { mode, size_hint: size.map(|s| s.saturating_sub(from)), unix_mode, expect, replaces: self.replaces().cloned(), rights: self.rights(), attrs: all.clone(), zone: reader.origin().zone, in_place_of_folder: self.clears.is_some() };
        self.old_holds(ddir, dname, true)?;
        let mut writer = match ddir.open_write(dname, &options, &self.ctl) {
            Ok(writer) => writer,
            Err(e) => {
                self.look_again = expect.is_some() && e.code == Code::Other(CHANGED);
                return Err(e);
            }
        };
        let mut copied = 0u64;
        self.sum = self.source.as_ref().filter(|was| was.sum.is_some() && from == 0).map(|_| Sha256::new());
        let whole = size.or_else(|| opened.as_ref().and_then(|s| s.size));
        self.job.update(|c| (c.file_done, c.file_total) = (Some(from), whole));
        let pumped = self.pump(&mut *reader, &mut *writer, from, &spath, &mut copied, sdir.in_archive());
        let (mut unmarked, mut lost) = (None, None);
        let finished = match pumped {
            Ok(true) => (|| {
                if self.rights().is_some() {
                    // the mark first: the rights may be such that we cannot
                    // write to the file by its name any more
                    unmarked = writer.mark().err();
                    lost = writer.keep_rights().map_err(|e| if e.path.is_none() { e.with_path(&dpath) } else { e })?;
                }
                if o.sync {
                    writer.sync()?;
                }
                Ok(())
            })(),
            Ok(false) => {
                // the file was skipped at a read error
                writer.abort();
                self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
                return Ok(Out::Left);
            }
            Err(e) => Err(e),
        };
        // (what was read is what was compared only when it is still that)
        let finished = finished.and_then(|()| match &self.source {
            Some(was) if !syncing::is_source(was, &*reader, sdir) => Err(syncing::other_source(&sdir.child_path(name))),
            Some(was) if !syncing::is_sum(was, self.sum.take().map(|sum| sum.finalize().into())) => Err(syncing::other_source(&sdir.child_path(name))),
            // (and what it replaces, the last thing before it does)
            _ => self.old_holds(ddir, dname, false),
        });
        if let Err(e) = finished {
            writer.abort();
            self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
            return Err(e);
        }
        let mut attrs = if mode != WriteMode::Append {
            all
        } else if from == base {
            // a resumed copy is the whole file now: the source's times,
            // and nothing else of the source's
            Attrs { mtime_ns: all.mtime_ns, atime_ns: all.atime_ns, ..Attrs::default() }
        } else {
            Attrs::default()
        };
        // before the times: it changes them. The file is worth having without
        // it, but not without a word
        let unmarked = unmarked.or_else(|| writer.mark().err());
        let timed = writer.takes_times(&attrs);
        // (the new file is there whole, under a name of its own: a server that refused
        // its last bytes says so before anything is asked of it or goes for it)
        let itself = writer.settled().and_then(|()| match writer.name_now() {
            Some(made) if moving && mode != WriteMode::Append => self.is_itself(sdir, name, ddir, dname, &made, mode == WriteMode::Create),
            _ => Ok(Some(false)),
        });
        if !matches!(itself, Ok(Some(false))) {
            writer.abort();
            self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
            return itself.map(|told| if told.is_some() { self.leave(SAME_FILE, &spath) } else { self.leave_for(&untold(), &spath) });
        }
        if !timed {
            (attrs.mtime_ns, attrs.atime_ns, attrs.ctime_ns) = (None, None, None);
            self.job.log(LogKind::Note, "attrs", &dpath, 0, Some("a time this system does not take"));
        }
        // what the new file is: the file the writer holds, under any name
        let written = writer.identity().or(expect.and_then(|e| e.identity));
        if let Some(clears) = self.clears.take() {
            let gone = self.clear_for(&clears, ddir, dname);
            if !matches!(gone, Ok(true)) {
                writer.abort();
                self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
                return gone.map(|_| Out::Left);
            }
        }
        self.job.seam("commit", &dpath);
        // (what is replaced on a server goes by the path)
        let placed = if mode == WriteMode::Replace { ddir.check_place(&self.ctl) } else { Ok(()) };
        if let Err(e) = placed {
            writer.abort();
            self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
            return Err(e);
        }
        let told = match writer.commit_and_tell(&attrs) {
            Ok(told) => told,
            Err(e) => {
                self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(copied));
                return Err(e);
            }
        };
        if let Some(lost) = lost {
            self.job.log(LogKind::Note, OWNER_ONLY, &dpath, 0, Some(&lost));
        }
        if let Some(e) = told {
            let kind = if e.code == Code::Other(OWNER_ONLY) { LogKind::Note } else { LogKind::Error };
            self.job.update(|c| c.errors += u64::from(kind == LogKind::Error));
            self.job.log(kind, e.code.as_str(), &dpath, 0, e.detail.as_deref());
        }
        let no_mark = unmarked.is_some();
        if let Some(e) = unmarked {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, NO_MARK, &dpath, e.errno, e.detail.as_deref());
        }
        self.note_made(dname, written);
        self.written = written;
        self.job.seam("written", &dpath);
        if moving && no_mark {
            // the copy is there without the mark, and the mark is on the
            // source only: the source stays, as after `changed`
            self.job.update(|c| c.files_done += 1);
            return Ok(Out::Left);
        }
        // A move on Unix holds the file open until its name is gone: the
        // inode number of an open file is given to no other file, so the
        // look before the removal cannot take a new file for this one. On
        // Windows the removal has a handle of its own, and where the system
        // removes a name only when the last handle closes, an open file
        // would keep the name in its folder.
        let held = (moving && cfg!(unix)).then_some(reader);
        if moving {
            // the source goes only when the new file is as long as what was read
            let there = ddir.stat(dname, false, &self.ctl)?;
            let expected = base.checked_add(copied);
            let complete = size.is_none_or(|s| from.checked_add(copied) == Some(s));
            if expected.is_none() || there.stat.as_ref().and_then(|s| s.size) != expected || !complete {
                self.job.update(|c| c.files_done += 1);
                return Err(Error::new(Code::Other(CHANGED)).with_path(&spath).with_detail("the copy is not as long as the source; the source stays"));
            }
            self.job.seam("moved", &spath);
            let was = looked.or(opened);
            if self.late {
                self.moved.insert(spath, Some(Facts::of(&was.unwrap_or_default())));
                self.job.update(|c| c.files_done += 1);
                return Ok(Out::Done);
            }
            let gone = self.drop_source(sdir, name, &spath, was.as_ref())?;
            drop(held);
            match gone {
                Some(true) => {}
                // the copy is there all the same
                Some(false) => {
                    self.job.update(|c| c.files_done += 1);
                    return Ok(Out::Left);
                }
                None => return Ok(Out::Left),
            }
        }
        self.job.update(|c| c.files_done += 1);
        Ok(Out::Done)
    }

    /// Reads to the end and writes, a chunk at a time; pause and cancel are
    /// looked at before every chunk. False: the user skipped the file at a
    /// read error. `unpacks`: the bytes come out of an archive.
    fn pump(&mut self, reader: &mut dyn Reader, writer: &mut dyn Writer, from: u64, spath: &Text, copied: &mut u64, unpacks: bool) -> Result<bool> {
        let chunk = self.o().chunk;
        let mut buf = std::mem::take(&mut self.buf);
        buf.resize(chunk, 0);
        let mut offset = from;
        let outcome = loop {
            if let Err(e) = self.job.checkpoint() {
                break Err(e);
            }
            let n = match reader.read_at(offset, &mut buf) {
                Ok(n) => n,
                Err(e) => match self.on_error(e, spath) {
                    Ok(Decision::Retry) => continue,
                    Ok(Decision::Skip) => break Ok(false),
                    Err(e) => break Err(e),
                },
            };
            if n == 0 {
                break Ok(true);
            }
            if unpacks {
                self.unpacked = self.unpacked.saturating_add(n as u64);
                if self.unpacked > self.o().max_unpacked {
                    self.fatal = true;
                    break Err(self.too_much(spath));
                }
            }
            if let Err(e) = writer.write(&buf[..n]) {
                break Err(e);
            }
            if let Some(sum) = &mut self.sum {
                sum.update(&buf[..n]);
            }
            let Some(next) = offset.checked_add(n as u64) else {
                break Err(Error::new(Code::Limit).with_path(spath).with_detail("a file longer than 2^64 bytes"));
            };
            offset = next;
            *copied += n as u64;
            self.job.update(|c| {
                c.bytes_done = c.bytes_done.saturating_add(n as u64);
                c.file_done = Some(offset);
            });
            self.job.seam("chunk", spath);
        };
        self.buf = buf;
        outcome
    }

    #[allow(clippy::too_many_arguments)]
    fn link_entry(&mut self, sdir: &dyn Dir, name: &Text, entry: &Entry, ddir: &dyn Dir, dname: Text, moving: bool, depth: u32) -> Result<Out> {
        let spath = self.src_text(sdir, name);
        // the text of a link in an archive or on a server is looked at
        // before it is made on a disk
        let mut checked = None;
        if checks_link(sdir, ddir) {
            let Some((text, kind)) = self.guarded(&spath, |run| sdir.read_link(name, &run.ctl))? else { return Ok(Out::Left) };
            let Some(text) = safe_link(&text, depth, ddir) else {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, UNSAFE_LINK, &spath, 0, Some("the link leads outside the folder"));
                return Ok(Out::Left);
            };
            checked = Some((text, kind));
        }
        let read_link = |ctl: &Control| match &checked {
            Some(link) => Ok(link.clone()),
            None => sdir.read_link(name, ctl),
        };
        let mut dname = dname;
        let mut again = 0;
        loop {
            self.job.checkpoint()?;
            let Some(good) = self.good_name(&spath, ddir, dname)? else { return Ok(Out::Left) };
            dname = good;
            let dpath = self.dst_text(ddir, &dname);
            let existing = match stat_opt(ddir, &dname, &self.ctl) {
                Ok(found) => found,
                Err(e) => match self.on_name_error(e, &dpath, &spath, ddir)? {
                    Next::Retry => continue,
                    Next::Name(other) => {
                        dname = other;
                        continue;
                    }
                    Next::Skip => return Ok(Out::Left),
                },
            };
            // does the link take the place of a file or a link?
            let mut replaced = false;
            if let Some(there) = existing.as_ref() {
                match self.same(sdir, name, entry, ddir, &dname, there) {
                    Same::No => {}
                    Same::Rename(is_one) => {
                        return match self.guarded(&spath, |run| Self::respell(sdir, name, ddir, &dname, is_one, &run.ctl))? {
                            Some(()) => {
                                self.note_made(&dname, identity_of(there));
                                self.job.update(|c| c.files_done += 1);
                                Ok(Out::Done)
                            }
                            None => Ok(Out::Left),
                        };
                    }
                    Same::Skip | Same::DropSource => return Ok(self.leave(SAME_FILE, &spath)),
                    Same::Untold => return Ok(self.leave_for(&untold(), &spath)),
                }
                match self.conflict(&spath, &dpath, entry, there, ddir, &dname, false)? {
                    Conflict::Rename(other) => {
                        dname = other;
                        continue;
                    }
                    Conflict::Overwrite if moving && there.is_link() && hearsay(sdir, ddir) && self.one_text(read_link(&self.ctl), ddir, &dname) => {
                        return Ok(self.leave_for(&may_be_itself("the text"), &spath));
                    }
                    // a file or a link; a folder is never written over
                    // (`conflict`)
                    Conflict::Overwrite => replaced = true,
                    Conflict::Left => return Ok(Out::Left),
                    _ => {
                        self.job.update(|c| c.skipped += 1);
                        return Ok(Out::Left);
                    }
                }
            }
            self.goes_to(&dpath);
            let times = |at: &Text| {
                if self.o().keep_times {
                    let st = entry.stat.as_ref();
                    let times = Attrs {
                        mtime_ns: st.and_then(|s| s.mtime_ns),
                        atime_ns: st.and_then(|s| s.atime_ns),
                        ..Attrs::default()
                    };
                    // a link's own times are a nicety; not every system sets them
                    let _ = ddir.set_attrs(at, &times, false, &self.ctl);
                }
            };
            // a move that copies: the link as it is just before its text is
            // read, and its removal when the copy is there (module text)
            let stale = std::cell::Cell::new(false);
            let itself = std::cell::Cell::new(Some(false));
            let own = || -> Result<Option<Stat>> {
                Ok(if moving && !self.late { sdir.stat(name, false, &self.ctl)?.stat } else { None })
            };
            let unlink = |was: Option<Stat>| -> Result<()> {
                self.job.seam("moved", &spath);
                remove_read(sdir, name, was.as_ref(), &self.ctl).inspect_err(|e| stale.set(e.code == Code::Other(CHANGED)))
            };
            let made = (|| {
                if !replaced {
                    // the name is free
                    if moving {
                        match sdir.rename_to(name, ddir, &dname, false, &self.ctl) {
                            Ok(()) => return Ok(false),
                            Err(e) if matches!(e.code, Code::CrossDevice | Code::Unsupported) => {}
                            Err(e) => return Err(e),
                        }
                    }
                    let was = own()?;
                    let (text, kind) = read_link(&self.ctl)?;
                    ddir.link(as_source(kind, entry), &text, &dname, &self.ctl)?;
                    times(&dname);
                    if moving && !self.late {
                        unlink(was)?;
                    }
                    return Ok(moving && self.late);
                }
                // The name is taken, and what has it goes only when the
                // link that replaces it is there: the link is made (or, for
                // a move, brought over) under a name of its own first.
                let tmp = beside(&dname, NEW_SUFFIX);
                let mut brought = false;
                if moving {
                    match sdir.rename_to(name, ddir, &tmp, false, &self.ctl) {
                        Ok(()) => brought = true,
                        Err(e) if matches!(e.code, Code::CrossDevice | Code::Unsupported) => {}
                        Err(e) => return Err(e),
                    }
                }
                let mut was = None;
                if !brought {
                    was = own()?;
                    let (text, kind) = read_link(&self.ctl)?;
                    ddir.link(as_source(kind, entry), &text, &tmp, &self.ctl)?;
                    times(&tmp);
                }
                let one = if moving && !brought { self.is_itself(sdir, name, ddir, &dname, &tmp, false) } else { Ok(Some(false)) };
                let put = one.and_then(|one| {
                    itself.set(one);
                    if one == Some(false) {
                        self.put_in_place(ddir, &tmp, &dname)
                    } else {
                        Err(untold())
                    }
                });
                if let Err(e) = put {
                    // as it was: the link back to its folder, or gone again
                    let ctl = Control::new();
                    let undone = if brought { ddir.rename_to(&tmp, sdir, name, false, &ctl) } else { ddir.remove(&tmp, &ctl) };
                    if let Err(u) = undone {
                        self.job.log(LogKind::Note, u.code.as_str(), &self.dst_text(ddir, &tmp), u.errno, Some("the link stays under this name"));
                    }
                    return Err(e);
                }
                if moving && !brought && !self.late {
                    unlink(was)?;
                }
                Ok(moving && !brought && self.late)
            })();
            match made {
                Err(_) if itself.get() == Some(true) => return Ok(self.leave(SAME_FILE, &spath)),
                Err(_) if itself.get().is_none() => return Ok(self.leave_for(&untold(), &spath)),
                Err(_) if stale.get() => {
                    // the link is made; what has the source name now is
                    // another entry, and it stays
                    self.note_made(&dname, None);
                    self.job.update(|c| {
                        c.files_done += 1;
                        c.errors += 1;
                    });
                    self.job.log(LogKind::Error, CHANGED, &spath, 0, Some(NOT_WHAT_WAS_COPIED));
                    return Ok(Out::Left);
                }
                Ok(later) => {
                    if later {
                        // its own facts: a listing may not have had them all
                        let facts = sdir.stat(name, false, &self.ctl).ok().and_then(|e| e.stat).unwrap_or_default();
                        self.moved.insert(spath.clone(), Some(Facts::of(&facts)));
                    }
                    self.note_made(&dname, None);
                    self.job.update(|c| c.files_done += 1);
                    return Ok(Out::Done);
                }
                Err(e) if !replaced && again < DECIDE_AGAIN && Self::name_taken(&e, ddir, &dname) => {
                    again += 1;
                    continue;
                }
                Err(e) => match self.on_name_error(e, &spath, &spath, ddir)? {
                    Next::Retry => continue,
                    Next::Name(other) => {
                        dname = other;
                        continue;
                    }
                    Next::Skip => return Ok(Out::Left),
                },
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn dir_entry(
        &mut self,
        sdir: &dyn Dir,
        name: &Text,
        entry: &Entry,
        ddir: &dyn Dir,
        dname: Text,
        moving: bool,
        stack: &mut Vec<(u64, u64)>,
        depth: u32,
    ) -> Result<Out> {
        let spath = self.src_text(sdir, name);
        let follow = self.o().follow_links && !moving;
        if depth >= MAX_DEPTH {
            // the folder is named, it stays where it is, and so does
            // everything above it (a move removes no folder that holds it)
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, Code::Limit.as_str(), &spath, 0, Some("too deep"));
            return Ok(Out::Left);
        }
        // The source folder is opened before anything is made: what is
        // copied is the folder that is open now, whatever its name leads
        // to later.
        self.job.seam("enter", &spath);
        let Some(ssub) = self.guarded(&spath, |run| sdir.open_dir(name, follow, &run.ctl))? else { return Ok(Out::Left) };
        let sid = ssub.identity();
        if moving {
            if let Some(e) = self.other_mount(sdir, name, sid.map(|id| id.0), Some(&*ssub), depth == 0) {
                return self.keep_mount(e, sdir, name).map(|()| Out::Left);
            }
        }
        let opened = ssub.own_stat().or_else(|| entry.stat.clone());
        if let Some(id) = sid {
            if self.chain.contains(&id) {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, INTO_ITSELF, &spath, 0, None);
                return Ok(Out::Left);
            }
            if stack.contains(&id) {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, Code::Loop.as_str(), &spath, 0, None);
                return Ok(Out::Left);
            }
        }
        let mut dname = dname;
        let mut again = 0;
        loop {
            self.job.checkpoint()?;
            let Some(good) = self.good_name(&spath, ddir, dname)? else { return Ok(Out::Left) };
            dname = good;
            let dpath = self.dst_text(ddir, &dname);
            let existing = match stat_opt(ddir, &dname, &self.ctl) {
                Ok(found) => found,
                Err(e) => match self.on_name_error(e, &dpath, &spath, ddir)? {
                    Next::Retry => continue,
                    Next::Name(other) => {
                        dname = other;
                        continue;
                    }
                    Next::Skip => return Ok(Out::Left),
                },
            };
            let mut created = false;
            match existing.as_ref() {
                None => {
                    self.goes_to(&dpath);
                    if moving {
                        self.job.seam("rename", &spath);
                        if self.keeps_new_mounts(sdir, name, true)? {
                            return Ok(Out::Left);
                        }
                        match sdir.rename_to(name, ddir, &dname, false, &self.ctl) {
                            Ok(()) => {
                                self.note_made(&dname, sid);
                                self.job.update(|c| c.files_done += 1);
                                return Ok(Out::Done);
                            }
                            Err(e) if matches!(e.code, Code::CrossDevice | Code::Unsupported) => {}
                            Err(e) if again < DECIDE_AGAIN && Self::name_taken(&e, ddir, &dname) => {
                                again += 1;
                                continue;
                            }
                            Err(e) => match self.on_name_error(e, &spath, &spath, ddir)? {
                                Next::Retry => continue,
                                Next::Name(other) => {
                                    dname = other;
                                    continue;
                                }
                                Next::Skip => return Ok(Out::Left),
                            },
                        }
                    }
                    match ddir.mkdir_private(&dname, &self.ctl) {
                        Ok(open) => {
                            created = true;
                            self.note_open(open, &dpath);
                        }
                        Err(e) if again < DECIDE_AGAIN && Self::name_taken(&e, ddir, &dname) => {
                            again += 1;
                            continue;
                        }
                        Err(e) => match self.on_name_error(e, &dpath, &spath, ddir)? {
                            Next::Retry => continue,
                            Next::Name(other) => {
                                dname = other;
                                continue;
                            }
                            Next::Skip => return Ok(Out::Left),
                        },
                    }
                }
                Some(there) => {
                    match self.same(sdir, name, entry, ddir, &dname, there) {
                        Same::No => {}
                        Same::Rename(is_one) => {
                            return match self.guarded(&spath, |run| Self::respell(sdir, name, ddir, &dname, is_one, &run.ctl))? {
                                Some(()) => {
                                    self.job.update(|c| c.files_done += 1);
                                    Ok(Out::Done)
                                }
                                None => Ok(Out::Left),
                            };
                        }
                        Same::Skip | Same::DropSource => return Ok(self.leave(SAME_FILE, &spath)),
                        Same::Untold => return Ok(self.leave_for(&untold(), &spath)),
                    }
                    if !is_real_folder(there) {
                        // a file or a link has the name: never entered
                        match self.conflict(&spath, &dpath, entry, there, ddir, &dname, false)? {
                            Conflict::Rename(other) => {
                                dname = other;
                                continue;
                            }
                            Conflict::Overwrite => {
                                // the new folder is made beside the entry
                                // and takes its name then: the entry goes
                                // only when the folder is there
                                let tmp = beside(&dname, NEW_SUFFIX);
                                let swapped = self.guarded(&dpath, |run| {
                                    let open = ddir.mkdir_private(&tmp, &run.ctl)?;
                                    run.note_open(open, &dpath);
                                    if let Err(e) = run.put_in_place(ddir, &tmp, &dname) {
                                        let _ = ddir.rmdir(&tmp, &Control::new());
                                        return Err(e);
                                    }
                                    Ok(())
                                })?;
                                if swapped.is_none() {
                                    return Ok(Out::Left);
                                }
                                created = true;
                            }
                            Conflict::Left => return Ok(Out::Left),
                            _ => {
                                self.job.update(|c| c.skipped += 1);
                                return Ok(Out::Left);
                            }
                        }
                    } else if self.is_twin(&dname, there) {
                        // a folder the job filled itself under this name:
                        // merging a second one into it is asked about
                        match self.conflict(&spath, &dpath, entry, there, ddir, &dname, false)? {
                            Conflict::Rename(other) => {
                                dname = other;
                                continue;
                            }
                            Conflict::Overwrite => {}
                            Conflict::Left => return Ok(Out::Left),
                            _ => {
                                self.job.update(|c| c.skipped += 1);
                                return Ok(Out::Left);
                            }
                        }
                    }
                }
            }
            if existing.is_some() {
                self.goes_to(&dpath);
            }
            // what has the name now, and only a folder that is no link
            self.job.seam("open", &dpath);
            let dsub = match ddir.open_dir(&dname, false, &self.ctl) {
                Ok(dir) => dir,
                Err(e) => match self.on_error(e, &dpath)? {
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(Out::Left),
                },
            };
            let did = dsub.identity();
            if did.is_some() && did == sid {
                return Ok(self.leave(SAME_FILE, &spath));
            }
            if depth == 0 && moving {
                let one = if created { Some(false) } else { self.same_folder(&*ssub, &*dsub) };
                if one == Some(true) {
                    return Ok(self.leave(SAME_FILE, &spath));
                }
                self.apart = one.is_some();
            }
            if moving && depth == 0 && self.o().count && self.ahead != Ahead::All {
                // this source is copied after all: now its entries are counted
                let mut seen = Vec::new();
                self.job.update(|c| c.files_total = c.files_total.map(|t| t.saturating_sub(1)));
                self.count(sdir, name, Some(entry), &mut seen, 0)?;
                self.is_counted();
            }
            // (a number that says nothing is no way to know it again: its name is)
            self.note_made(&dname, did.filter(|id| is_number(id.1)));
            if let Some(id) = did {
                self.chain.push(id);
            }
            if let Some(id) = sid {
                stack.push(id);
            }
            // what is written in this folder is remembered while it is filled
            self.made.push(Made::default());
            let inside = self.children(&*ssub, &*dsub, moving, stack, depth);
            self.made.pop();
            if sid.is_some() {
                stack.pop();
            }
            if did.is_some() {
                self.chain.pop();
            }
            let all = match inside {
                Ok(all) => all,
                Err(e) => {
                    drop(dsub);
                    if created {
                        // the job made it: it goes again when nothing is in it
                        let _ = ddir.rmdir(&dname, &Control::new());
                    }
                    return Err(e);
                }
            };
            if created {
                // the folder is the job's: now it gets what the source has,
                // or what a new folder gets
                let mut attrs = self.kept_attrs(opened.as_ref(), sdir, ddir);
                if attrs.mode.is_none() {
                    attrs.mode = self.mode_of_new(&*dsub, &self.dst_scheme);
                }
                if !attrs.is_empty() {
                    if let Err(e) = dsub.set_own_attrs(&attrs, &self.ctl) {
                        self.job.log(LogKind::Note, "attrs", &dpath, e.errno, Some(e.code.as_str()));
                    }
                }
            }
            drop(dsub);
            if !all {
                return Ok(Out::Left);
            }
            if moving && self.late {
                self.moved.insert(spath, None);
            } else if moving && !created && !self.apart {
                return Ok(self.leave_for(&untold(), &spath));
            } else if moving {
                drop(ssub);
                if self.guarded(&spath, |run| sdir.rmdir(name, &run.ctl))?.is_none() {
                    return Ok(Out::Left);
                }
            }
            return Ok(Out::Done);
        }
    }

    /// Every entry of the open source folder into the open destination
    /// folder. True when nothing was left behind.
    fn children(&mut self, ssub: &dyn Dir, dsub: &dyn Dir, moving: bool, stack: &mut Vec<(u64, u64)>, depth: u32) -> Result<bool> {
        let spath = location_text(&self.src_scheme, ssub.path());
        let Some(entries) = self.guarded(&spath, |run| list_all(ssub, &run.ctl))? else { return Ok(false) };
        let mut all = true;
        for entry in entries {
            let name = entry.name.clone();
            let dev = entry.stat.as_ref().and_then(|s| s.dev).filter(|_| moving);
            if let Some(e) = self.other_mount(ssub, &name, dev, None, false) {
                self.keep_mount(e, ssub, &name)?;
                all = false;
                continue;
            }
            if self.entry(ssub, &name, Some(entry), dsub, name.clone(), moving, stack, depth + 1)? == Out::Left {
                all = false;
            }
        }
        Ok(all)
    }

    // ---- delete -----------------------------------------------------------------

    fn delete(&mut self) -> Result<()> {
        let job = self.job;
        let o = self.o();
        if o.count {
            if o.trash {
                let n = job.spec.sources.len() as u64;
                job.update(|c| c.files_total = Some(n));
            } else {
                self.count_sources(self.sources())?;
            }
        }
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            let Some((dir, name)) = self.open_source((loc, away), true)? else { continue };
            if self.keeps_mounts(&*dir, &name)? {
                continue;
            }
            if o.trash {
                match self.to_trash(&*dir, &name, None)? {
                    Trashed::Done => {
                        job.update(|c| c.files_done += 1);
                        self.went(loc, &*dir, &name);
                        continue;
                    }
                    Trashed::Skip => continue,
                    Trashed::Delete => {
                        // (the question may have waited for long)
                        if self.keeps_new_mounts(&*dir, &name, false)? {
                            continue;
                        }
                        if o.count {
                            // this one is removed entry by entry after all
                            job.update(|c| c.files_total = c.files_total.map(|t| t.saturating_sub(1)));
                            self.count(&*dir, &name, None, &mut Vec::new(), 0)?;
                        }
                    }
                }
            }
            if self.remove_entry(&*dir, &name, None, 0)? == Out::Done {
                self.went(loc, &*dir, &name);
            }
        }
        Ok(())
    }

    /// Puts the entry into the trash; a sync says with `seen` what it is, and
    /// that is asked right before every try, and of what arrived in the trash
    /// (`trash.rs`). Only the answer "the trash cannot
    /// take this" (`no-trash`) leads to the question whether to delete for
    /// good. Any other failure (the entry is gone, may not be touched, is in
    /// use) is an error like every other: retry or skip, and never a delete.
    fn to_trash(&mut self, dir: &dyn Dir, name: &Text, seen: Option<&syncing::Seen<'_>>) -> Result<Trashed> {
        let path = self.src_text(dir, name);
        let e = loop {
            self.job.checkpoint()?;
            self.job.seam("trash", &path);
            if self.keeps_new_mounts(dir, name, true)? {
                return Ok(Trashed::Skip);
            }
            let put = match seen {
                None => trash::put(dir, name, &self.ctl).map(|()| trash::Put::Good),
                Some(seen) => {
                    let before = || {
                        seen.is_all(dir, name, &syncing::Look { ctl: &self.ctl, tick: &|| self.job.checkpoint(), moved: false, reads: Some(self.job) })?;
                        self.job.seam("seen", &path);
                        Ok(())
                    };
                    // (it is there: this look is not to be stopped)
                    let after = |bin: &dyn Dir, name: &Text| {
                        self.job.seam("arrived", &path);
                        seen.is_all(bin, name, &syncing::Look { ctl: &Control::new(), tick: &|| Ok(()), moved: true, reads: None })
                    };
                    trash::put_looked(dir, name, &self.ctl, Some(&trash::Look { before: &before, after: &after }))
                }
            };
            match put {
                Ok(trash::Put::Good) => return Ok(Trashed::Done),
                Ok(trash::Put::Other { place, why }) => {
                    let at = place.map_or_else(|| "in the trash, under the name it had".to_string(), |at| format!("in the trash: {}", crate::sniff::shown(&at, usize::MAX)));
                    let what = why.detail.unwrap_or_default();
                    self.job.update(|c| c.errors += 1);
                    self.job.log(LogKind::Error, CHANGED, &path, why.errno, Some(&format!("what went is not what was compared ({what})\n{at}")));
                    return Ok(Trashed::Done);
                }
                Err(e) if e.code == Code::Cancelled => return Err(e),
                Err(e) if e.code == Code::Other(NO_TRASH) => break e,
                Err(e) => match self.on_error(e, &path)? {
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(Trashed::Skip),
                },
            }
        };
        let code = e.code.as_str();
        let choice = match self.o().no_trash {
            NoTrash::Delete => "delete".to_string(),
            NoTrash::Skip => "skip".to_string(),
            NoTrash::Ask => match self.kept.get("trash") {
                Some(answer) => answer.choice.clone(),
                None => {
                    let answer = self.job.ask(Question::new("trash", code, &path))?;
                    if answer.for_all {
                        self.kept.insert("trash".to_string(), answer.clone());
                    }
                    answer.choice
                }
            },
        };
        if choice == "delete" {
            return Ok(Trashed::Delete);
        }
        self.job.log(LogKind::LeftOut, code, &path, e.errno, e.detail.as_deref());
        self.job.update(|c| c.skipped += 1);
        Ok(Trashed::Skip)
    }

    /// Removes the entry `name` of the open folder `dir` for good: a folder
    /// with everything in it, a link as the link. No link is followed: a
    /// folder is entered through `Dir::open_dir` without `follow`, which
    /// opens only a folder that is no link, and its entries are removed by
    /// their names in the folder that is open.
    fn remove_entry(&mut self, dir: &dyn Dir, name: &Text, listed: Option<Entry>, depth: u32) -> Result<Out> {
        self.job.checkpoint()?;
        let path = self.src_text(dir, name);
        self.job.update(|c| c.current = path.clone());
        let mut listed = listed;
        loop {
            self.job.checkpoint()?;
            let entry = match listed.take() {
                Some(e) => e,
                None => match self.guarded(&path, |run| dir.stat(name, false, &run.ctl))? {
                    Some(e) => e,
                    None => return Ok(Out::Left),
                },
            };
            let dev = entry.stat.as_ref().and_then(|s| s.dev);
            if let Some(e) = self.other_mount(dir, name, dev, None, depth == 0) {
                return self.keep_mount(e, dir, name).map(|()| Out::Left);
            }
            if !is_real_folder(&entry) {
                self.job.seam("delete", &path);
                match dir.remove(name, &self.ctl) {
                    Ok(()) => {
                        let size = if entry.is_link() { 0 } else { size_of(&entry) };
                        self.job.update(|c| {
                            c.files_done += 1;
                            c.bytes_done = c.bytes_done.saturating_add(size);
                        });
                        return Ok(Out::Done);
                    }
                    Err(e) => match self.on_error(e, &path)? {
                        Decision::Retry => continue,
                        Decision::Skip => return Ok(Out::Left),
                    },
                }
            }
            if depth >= MAX_DEPTH {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, Code::Limit.as_str(), &path, 0, Some("too deep"));
                return Ok(Out::Left);
            }
            self.job.seam("enter", &path);
            let sub = match dir.open_dir(name, false, &self.ctl) {
                Ok(sub) => sub,
                Err(e) => match self.on_error(e, &path)? {
                    // look again: the name may be a link by now
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(Out::Left),
                },
            };
            if let Some(e) = self.other_mount(dir, name, sub.identity().map(|id| id.0), Some(&*sub), depth == 0) {
                return self.keep_mount(e, dir, name).map(|()| Out::Left);
            }
            let Some(entries) = self.guarded(&path, |run| list_all(&*sub, &run.ctl))? else { return Ok(Out::Left) };
            let mut all = true;
            for e in entries {
                let child = e.name.clone();
                if self.remove_entry(&*sub, &child, Some(e), depth + 1)? == Out::Left {
                    all = false;
                }
            }
            drop(sub);
            if !all {
                return Ok(Out::Left);
            }
            self.job.seam("leave", &path);
            match dir.rmdir(name, &self.ctl) {
                Ok(()) => return Ok(Out::Done),
                Err(e) => match self.on_error(e, &path)? {
                    Decision::Retry => continue,
                    Decision::Skip => return Ok(Out::Left),
                },
            }
        }
    }

    // ---- mkdir, link, attrs -----------------------------------------------------

    fn mkdir(&mut self) -> Result<()> {
        let job = self.job;
        let n = job.spec.sources.len() as u64;
        job.update(|c| c.files_total = Some(n));
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            self.away = away.clone();
            let text = loc.to_text();
            self.src_scheme = loc.scheme.clone();
            job.update(|c| c.current = text.clone());
            let made = self.guarded(&text, |run| {
                let (provider, _) = job.shared().resolve(loc)?;
                // the nearest folder above that is there
                let mut missing = Vec::new();
                let mut at = loc.clone();
                // one round for each folder of the path, towards the root
                loop {
                    run.job.checkpoint()?;
                    // a link to a folder is one here too (`DIR`)
                    match provider.stat_checked(&at.path, false, &run.away, &run.ctl) {
                        Ok(e) if e.is_dir() => break,
                        Ok(e) => {
                            // (a link that leads away says nothing of its
                            // end by itself: it is asked with the pairs)
                            let end = e.is_link().then(|| provider.stat_checked(&at.path, true, &run.away, &run.ctl));
                            match end {
                                Some(Ok(end)) if end.is_dir() => break,
                                Some(Err(e)) if e.code != Code::NotFound => return Err(e),
                                _ => return Err(Error::new(Code::NotADirectory).with_path(&at.to_text())),
                            }
                        }
                        Err(e) if e.code == Code::NotFound => {
                            missing.push(at.name());
                            at = at.parent().ok_or(e)?;
                        }
                        Err(e) => return Err(e),
                    }
                }
                if missing.is_empty() {
                    return Err(Error::new(Code::Exists).with_path(&text));
                }
                let mut dir = run.folder(&at, true)?;
                for name in missing.iter().rev() {
                    dir.check_name(name)?;
                    match dir.mkdir(name, &run.ctl) {
                        Ok(()) => {}
                        Err(e) if e.code == Code::Exists => {}
                        Err(e) => return Err(e),
                    }
                    dir = dir.open_dir(name, true, &run.ctl)?;
                }
                Ok(())
            })?;
            if made.is_some() {
                job.update(|c| c.files_done += 1);
            }
        }
        Ok(())
    }

    fn link(&mut self) -> Result<()> {
        let job = self.job;
        let o = self.o();
        let Some(dest) = job.spec.destination.as_ref() else {
            return Err(Error::new(Code::InvalidArgument).with_detail("no destination"));
        };
        self.dst_scheme = dest.scheme.clone();
        let ddir = self.folder(dest, true)?;
        let n = job.spec.sources.len() as u64;
        job.update(|c| c.files_total = Some(n));
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            self.away = away.clone();
            let text = loc.to_text();
            self.src_scheme = loc.scheme.clone();
            job.update(|c| c.current = text.clone());
            let name = o.name.clone().unwrap_or_else(|| loc.name());
            let Some(name) = self.good_name(&text, &*ddir, name)? else { continue };
            let made = self.guarded(&text, |run| {
                if loc.scheme != dest.scheme {
                    return Err(Error::new(Code::Unsupported).with_path(&text).with_detail("a link to another provider"));
                }
                if o.link == LinkKind::Junction {
                    // a junction leads to a folder and to nothing else
                    let (provider, at) = job.shared().resolve(loc)?;
                    if !provider.stat_checked(&at, true, &run.away, &run.ctl)?.is_dir() {
                        return Err(Error::new(Code::NotADirectory).with_path(&text).with_detail("a junction to a file"));
                    }
                }
                match o.link {
                    LinkKind::Symbolic => {
                        // on a server: the path there, without the site
                        let there = if o.text.is_none() { crate::sftp::link_text(loc, dest)? } else { None };
                        let text = o.text.as_ref().or(there.as_ref()).unwrap_or(&loc.path);
                        let known = o.link_folder.or_else(|| ddir.link_leads_to_folder(text, &run.ctl));
                        let kind = if known == Some(true) { LinkKind::SymbolicFolder } else { LinkKind::SymbolicFile };
                        ddir.link(kind, text, &name, &run.ctl)?;
                        if known.is_none() {
                            job.log(LogKind::Note, FILE_LINK, &location_text(&dest.scheme, &ddir.child_path(&name)), 0, None);
                        }
                        Ok(())
                    }
                    // from open folder to open folder, each one come to by
                    // its own links
                    LinkKind::Hard if loc.is_local() => match loc.parent().filter(|_| !loc.is_root()) {
                        Some(parent) => ddir.hard_link(&*run.reach(&parent)?, &loc.name(), &name, &run.ctl),
                        None => Err(Error::new(Code::IsADirectory).with_path(&text)),
                    },
                    kind => ddir.link(kind, &loc.path, &name, &run.ctl),
                }
            })?;
            if made.is_some() {
                job.update(|c| c.files_done += 1);
            }
        }
        Ok(())
    }

    fn attrs(&mut self) -> Result<()> {
        let job = self.job;
        let o = self.o();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as i128);
        let time = |n: usize, given: Option<i128>| if o.now[n] { Some(now) } else { given };
        let times = [time(0, o.mtime_ns), time(1, o.atime_ns), time(2, o.ctime_ns)];
        for source in self.sources() {
            job.checkpoint()?;
            let Some((dir, name)) = self.open_source(source, true)? else { continue };
            self.attrs_entry(&*dir, &name, self.o().follow, times, 0)?;
        }
        Ok(())
    }

    /// `follow`: for a source that is a link, what the link points to gets
    /// the attributes. That is all `follow` does: below a source, and with
    /// `recursive`, only a folder that is no link is entered, so nothing
    /// outside the trees the user named is changed.
    /// `times`: modification, access, creation.
    fn attrs_entry(&mut self, dir: &dyn Dir, name: &Text, follow: bool, times: [Option<i128>; 3], depth: u32) -> Result<()> {
        self.job.checkpoint()?;
        let o = self.o();
        let path = self.src_text(dir, name);
        self.job.update(|c| c.current = path.clone());
        // the entry itself first: is the name a link?
        let Some(own) = self.guarded(&path, |run| dir.stat(name, false, &run.ctl))? else { return Ok(()) };
        let through = follow && own.is_link();
        let entry = if through {
            let Some(target) = self.guarded(&path, |run| dir.stat(name, true, &run.ctl))? else { return Ok(()) };
            target
        } else {
            own.clone()
        };
        let caps = dir.caps();
        let st = entry.stat.clone().unwrap_or_default();
        let a_link = own.is_link() && !through;
        let mut attrs = Attrs { uid: o.uid, gid: o.gid, mtime_ns: times[0], atime_ns: times[1], ctime_ns: times[2], ..Attrs::default() };
        // a link has no permission bits of its own
        if caps.has(Caps::MODE) && !a_link && (o.mode.is_some() || (o.mode_set | o.mode_clear | o.mode_x) != 0) {
            let runs = entry.is_dir() || st.mode.is_some_and(|m| m & 0o111 != 0);
            attrs.mode = o.mode.or(st.mode).map(|m| (m & !o.mode_clear) | o.mode_set | if runs { o.mode_x } else { 0 });
            // (module text: what goes with the old owner stays away)
            attrs.setid_only = (o.mode.is_none() && (o.uid.is_some() || o.gid.is_some())).then_some(o.mode_set & 0o6000);
        }
        if caps.has(Caps::WIN_ATTRS) && (o.attrs_set != 0 || o.attrs_clear != 0) {
            attrs.win_attrs = Some((st.attrs & !o.attrs_clear) | o.attrs_set);
        }
        // nor has it flags, and neither has a device or a pipe
        let mut no_flags = None;
        if (o.inode_set | o.inode_clear) != 0 && !a_link && entry.flags & SPECIAL == 0 {
            let facts = self.guarded(&path, |run| dir.inode_flags(name, through, &run.ctl))?;
            match facts.map(|facts| facts.map(|facts| facts.plan(o.inode_set, o.inode_clear, entry.is_dir()))) {
                // (that has its line, and the other changes can work)
                None => {}
                Some(None) => no_flags = Some("there are no inode flags here".to_string()),
                Some(Some(plan)) => {
                    if plan.not_here != 0 {
                        no_flags = Some(format!("nobody can change these flags here: {}", crate::inode::letters(plan.not_here)));
                    }
                    if plan.folders != 0 {
                        let detail = format!("only a folder has these flags: {}", crate::inode::letters(plan.folders));
                        self.job.log(LogKind::Note, Code::Unsupported.as_str(), &path, 0, Some(&detail));
                    }
                    attrs.inode = Some((plan.set, plan.clear)).filter(|(set, clear)| (set | clear) != 0);
                }
            }
        }
        // never through a link, whatever `follow` says
        let enter = o.recursive == Some(true) && is_real_folder(&own);
        // what waits until the content of a folder is done (module text)
        let last = if enter { after_content(&mut attrs) } else { Attrs::default() };
        let some = !attrs.is_empty() || !last.is_empty();
        let mut good = attrs.is_empty() || self.guarded(&path, |run| dir.set_attrs(name, &attrs, through, &run.ctl))?.is_some();
        if good {
            // the bits this user cannot set, or the system took away
            let owner = attrs.uid.is_some() || attrs.gid.is_some();
            let want = attrs.mode.or(st.mode.filter(|_| owner)).unwrap_or(0) & 0o6000;
            if want != 0 && !a_link {
                let now = dir.stat(name, through, &self.ctl).ok().and_then(|e| e.stat?.mode);
                let lost = now.map_or(0, |now| want & !now);
                if lost != 0 {
                    let names = [(0o4000, "set-user-id"), (0o2000, "set-group-id")].iter().filter(|(bit, _)| lost & bit != 0);
                    let detail = format!("{:04o} ({})", lost, names.map(|(_, name)| *name).collect::<Vec<_>>().join(", "));
                    self.job.log(LogKind::Note, SETID_CLEARED, &path, 0, Some(&detail));
                }
            }
        }
        if enter {
            if depth >= MAX_DEPTH {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, Code::Limit.as_str(), &path, 0, Some("too deep"));
            } else if let Some(sub) = self.guarded(&path, |run| dir.open_dir(name, false, &run.ctl))? {
                if let Some(entries) = self.guarded(&path, |run| list_all(&*sub, &run.ctl))? {
                    for e in entries {
                        self.attrs_entry(&*sub, &e.name, false, times, depth + 1)?;
                    }
                }
            }
            if good && !last.is_empty() {
                self.job.update(|c| c.current = path.clone());
                good = self.guarded(&path, |run| dir.set_attrs(name, &last, false, &run.ctl))?.is_some();
            }
        }
        if good && some {
            self.job.update(|c| c.files_done += 1);
        }
        if let Some(detail) = no_flags {
            self.guarded(&path, |_| Err::<(), _>(Error::new(Code::Unsupported).with_path(&path).with_detail(detail.as_str())))?;
        }
        Ok(())
    }

    // ---- checksum, size, parts --------------------------------------------------

    fn checksum(&mut self) -> Result<()> {
        let job = self.job;
        let mut out: Option<Box<dyn Writer>> = None;
        if let Some(dest) = job.spec.destination.as_ref() {
            let parent = dest.parent().ok_or_else(|| Error::new(Code::InvalidArgument).with_path(&dest.to_text()))?;
            let dir = self.reach(&parent)?;
            let name = dest.name();
            dir.check_name(&name)?;
            out = Some(dir.open_write(&name, &WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() }, &self.ctl)?);
        }
        if self.o().count {
            self.count_sources(self.sources())?;
        }
        let mut walked = Ok(());
        for source in self.sources() {
            walked = (|| {
                job.checkpoint()?;
                let Some((dir, name)) = self.open_source(source, false)? else { return Ok(()) };
                self.sum_entry(&*dir, &name, &name, true, 0, &mut out)
            })();
            if walked.is_err() {
                break;
            }
        }
        match (walked, out) {
            (Ok(()), Some(writer)) => {
                let mut summed = false;
                job.update(|c| summed = c.files_done > 0);
                if summed {
                    return writer.commit(&Attrs::default());
                }
                // an empty file would say that there was nothing to check,
                // and take the place of one that says something
                writer.abort();
                let to = job.spec.destination.as_ref().map(Location::to_text).unwrap_or_default();
                job.log(LogKind::Note, NOTHING_SUMMED, &to, 0, Some("no file of sums was written"));
                Ok(())
            }
            (Err(e), Some(writer)) => {
                writer.abort();
                Err(e)
            }
            (result, None) => result,
        }
    }

    /// Reads the file to its end: its digest in hex, and its length.
    fn digest(&mut self, reader: &mut dyn Reader, algo: Algo) -> Result<(String, u64)> {
        let mut sum = Sum::new(algo);
        let chunk = self.o().chunk;
        let mut buf = std::mem::take(&mut self.buf);
        buf.resize(chunk, 0);
        let mut offset = 0u64;
        let whole = reader.size();
        self.job.update(|c| (c.file_done, c.file_total) = (Some(0), whole));
        let read = loop {
            if let Err(e) = self.job.checkpoint() {
                break Err(e);
            }
            match reader.read_at(offset, &mut buf) {
                Ok(0) => break Ok(()),
                Ok(n) => {
                    sum.update(&buf[..n]);
                    offset = offset.saturating_add(n as u64);
                    self.job.update(|c| {
                        c.bytes_done = c.bytes_done.saturating_add(n as u64);
                        c.file_done = Some(offset);
                    });
                    self.job.seam("summed", &Text::new());
                }
                Err(e) => {
                    self.job.update(|c| c.bytes_done = c.bytes_done.saturating_sub(offset));
                    break Err(e);
                }
            }
        };
        self.buf = buf;
        self.job.update(|c| c.put_down());
        read.map(|()| (sum.hex(), offset))
    }

    /// `rel` is the entry's path below the source's folder, with `/`.
    fn sum_entry(&mut self, dir: &dyn Dir, name: &Text, rel: &Text, top: bool, depth: u32, out: &mut Option<Box<dyn Writer>>) -> Result<()> {
        self.job.checkpoint()?;
        let path = self.src_text(dir, name);
        self.job.update(|c| c.current = path.clone());
        // the source a user named may be a link; below it none is followed
        let Some(entry) = self.guarded(&path, |run| dir.stat(name, top, &run.ctl))? else { return Ok(()) };
        if entry.is_dir() && (top || !entry.is_link()) {
            if depth >= MAX_DEPTH {
                self.job.update(|c| c.errors += 1);
                self.job.log(LogKind::Error, Code::Limit.as_str(), &path, 0, Some("too deep"));
                return Ok(());
            }
            let Some(sub) = self.guarded(&path, |run| dir.open_dir(name, top, &run.ctl))? else { return Ok(()) };
            let Some(mut entries) = self.guarded(&path, |run| list_all(&*sub, &run.ctl))? else { return Ok(()) };
            entries.sort_by(|a, b| a.name.as_bytes().cmp(b.name.as_bytes()));
            for e in entries {
                let mut below = rel.clone();
                below.push_str("/");
                below.push(&e.name);
                self.sum_entry(&*sub, &e.name, &below, false, depth + 1, out)?;
            }
            return Ok(());
        }
        if (entry.is_link() && !top) || entry.flags & SPECIAL != 0 {
            self.leave(SPECIAL_FILE, &path);
            return Ok(());
        }
        let algo = self.o().algo;
        let summed = self.guarded(&path, |run| {
            let mut reader = dir.open_read(name, top, &run.ctl)?;
            run.digest(&mut *reader, algo)
        })?;
        let Some((hex, size)) = summed else { return Ok(()) };
        match out.as_mut() {
            Some(writer) => {
                writer.write(&sum_line(&hex, rel.as_bytes()))?;
            }
            None => self.job.result(vec![Value::Text(path), Value::Text(Text::from(hex)), Value::from(size)])?,
        }
        self.job.update(|c| c.files_done += 1);
        Ok(())
    }

    fn size(&mut self) -> Result<()> {
        let job = self.job;
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            let Some((dir, name)) = self.open_source((loc, away), false)? else { continue };
            let mut total = (0u64, 0u64, 0u64);
            self.size_entry(&*dir, &name, None, 0, &mut total)?;
            job.result(vec![Value::Text(loc.to_text()), Value::from(total.0), Value::from(total.1), Value::from(total.2)])?;
        }
        Ok(())
    }

    /// Adds the entry to `total` (files, folders, bytes). A link counts as
    /// one file of no bytes and is never followed.
    fn size_entry(&mut self, dir: &dyn Dir, name: &Text, listed: Option<Entry>, depth: u32, total: &mut (u64, u64, u64)) -> Result<()> {
        self.job.checkpoint()?;
        let path = self.src_text(dir, name);
        let entry = match listed {
            Some(e) if e.stat.is_some() => e,
            _ => match self.guarded(&path, |run| dir.stat(name, false, &run.ctl))? {
                Some(e) => e,
                None => return Ok(()),
            },
        };
        if !is_real_folder(&entry) {
            let size = if entry.is_link() { 0 } else { size_of(&entry) };
            total.0 += 1;
            total.2 = total.2.saturating_add(size);
            return Ok(());
        }
        total.1 += 1;
        if depth >= MAX_DEPTH {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, Code::Limit.as_str(), &path, 0, Some("too deep"));
            return Ok(());
        }
        self.job.update(|c| c.current = path.clone());
        self.job.seam("enter", &path);
        let Some(sub) = self.guarded(&path, |run| dir.open_dir(name, false, &run.ctl))? else { return Ok(()) };
        let Some(entries) = self.guarded(&path, |run| list_all(&*sub, &run.ctl))? else { return Ok(()) };
        for e in entries {
            let child = e.name.clone();
            self.size_entry(&*sub, &child, Some(e), depth + 1, total)?;
        }
        self.job.update(|c| {
            c.files_done = total.0;
            c.bytes_done = total.2;
        });
        Ok(())
    }

    fn parts(&mut self) -> Result<()> {
        let job = self.job;
        let deep = self.o().recursive != Some(false);
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            self.away = away.clone();
            let text = loc.to_text();
            self.src_scheme = loc.scheme.clone();
            job.update(|c| c.current = text.clone());
            let opened = self.guarded(&text, |run| run.reach(loc))?;
            let Some(dir) = opened else { continue };
            self.parts_in(&*dir, deep, 0)?;
        }
        Ok(())
    }

    fn parts_in(&mut self, dir: &dyn Dir, deep: bool, depth: u32) -> Result<()> {
        let here = location_text(&self.src_scheme, dir.path());
        let Some(entries) = self.guarded(&here, |run| list_all(dir, &run.ctl))? else { return Ok(()) };
        for e in entries {
            self.job.checkpoint()?;
            // A part file is a plain file whose name ends as part files do.
            // What a replace left under its other name is a file, a link or
            // a folder.
            let plain = !e.is_dir() && !e.is_link() && e.flags & SPECIAL == 0;
            let form = leftover_form(&e.name).filter(|form| if *form == "part" { plain } else { e.flags & SPECIAL == 0 });
            if let Some(form) = form {
                let st = e.stat.as_ref().filter(|_| !e.is_dir());
                self.job.result(vec![
                    Value::Text(self.src_text(dir, &e.name)),
                    Value::from(st.and_then(|s| s.size)),
                    e.stat.as_ref().and_then(|s| s.mtime_ns).map(Value::Int).unwrap_or(Value::None),
                    Value::Text(Text::from(form)),
                ])?;
                self.job.update(|c| c.files_done += 1);
            }
            if is_real_folder(&e) {
                if !deep {
                    continue;
                }
                let path = self.src_text(dir, &e.name);
                if depth >= MAX_DEPTH {
                    self.job.update(|c| c.errors += 1);
                    self.job.log(LogKind::Error, Code::Limit.as_str(), &path, 0, Some("too deep"));
                    continue;
                }
                self.job.update(|c| c.current = path.clone());
                let Some(sub) = self.guarded(&path, |run| dir.open_dir(&e.name, false, &run.ctl))? else { continue };
                self.parts_in(&*sub, deep, depth + 1)?;
            }
        }
        Ok(())
    }
}

/// What kind of leftover the name is the name of, by its form alone:
/// `part` for `<name>.connav-part`, `old` and `new` for
/// `<start>~<16 hex digits>.connav-old` and `.connav-new` (`beside`). The
/// start is never empty: it is the beginning of a name, and a name has a
/// letter at least.
fn leftover_form(name: &Text) -> Option<&'static str> {
    let bytes = name.as_bytes();
    if bytes.len() > PART_SUFFIX.len() && bytes.ends_with(PART_SUFFIX.as_bytes()) {
        return Some("part");
    }
    for (suffix, form) in [(OLD_SUFFIX, "old"), (NEW_SUFFIX, "new")] {
        let Some(start) = bytes.strip_suffix(suffix.as_bytes()) else { continue };
        let Some(at) = start.len().checked_sub(17).filter(|&at| at > 0) else { continue };
        if start[at] == b'~' && start[at + 1..].iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
            return Some(form);
        }
    }
    None
}

/// One line of a checksum file, in the form of `sha256sum` and `md5sum`:
/// digest, " *", name. A name with a backslash, a line feed or a carriage
/// return in it is written with `\\`, `\n` and `\r`, and the line then
/// begins with a backslash (GNU coreutils manual, "md5sum invocation":
/// "each problematic character in the file name is escaped with a
/// backslash" and the line starts with one), so a name can never begin a
/// line of its own.
fn sum_line(hex: &str, name: &[u8]) -> Vec<u8> {
    let odd = name.iter().any(|b| matches!(b, b'\\' | b'\n' | b'\r'));
    let mut line = Vec::with_capacity(hex.len() + name.len() + 4);
    if odd {
        line.push(b'\\');
    }
    line.extend_from_slice(hex.as_bytes());
    line.extend_from_slice(b" *");
    for &b in name {
        match b {
            b'\\' => line.extend_from_slice(b"\\\\"),
            b'\n' => line.extend_from_slice(b"\\n"),
            b'\r' => line.extend_from_slice(b"\\r"),
            other => line.push(other),
        }
    }
    line.push(b'\n');
    line
}

/// A digest in the making.
enum Sum {
    Sha256(sha2::Sha256),
    Md5(md5::Md5),
    Crc32(crc32fast::Hasher),
}

impl Sum {
    fn new(algo: Algo) -> Sum {
        match algo {
            Algo::Sha256 => Sum::Sha256(sha2::Sha256::new()),
            Algo::Md5 => Sum::Md5(md5::Md5::new()),
            Algo::Crc32 => Sum::Crc32(crc32fast::Hasher::new()),
        }
    }

    fn update(&mut self, data: &[u8]) {
        match self {
            Sum::Sha256(h) => h.update(data),
            Sum::Md5(h) => h.update(data),
            Sum::Crc32(h) => h.update(data),
        }
    }

    fn hex(self) -> String {
        fn hex_of(bytes: &[u8]) -> String {
            bytes.iter().map(|b| format!("{b:02x}")).collect()
        }
        match self {
            Sum::Sha256(h) => hex_of(h.finalize().as_slice()),
            Sum::Md5(h) => hex_of(h.finalize().as_slice()),
            Sum::Crc32(h) => format!("{:08x}", h.finalize()),
        }
    }
}

#[cfg(test)]
mod tests;

# Sessions: SFTP, SCP and FTP

[Contents](index.md)

A session is an entry of your own list: a server, and how ConNAV reaches it. The folders of the server open in a panel like folders of the disk. This help calls such a server a site. ConNAV uses the `ssh` program of the system (OpenSSH) for SFTP and SCP, and connects to FTP servers itself.

## The list of sessions

"Sessions" in the Commands menu, or `sftp:` on [the command line](shell.md#the-command-line), opens the list. A `*` marks the sessions that are connected.

| Key | What it does |
|---|---|
| `Enter` | connect, or open a folder of the list |
| `Insert` | new session |
| `F4` | change it |
| `F5` | make a copy of it |
| `F8` or `Delete` | remove it, after a question |
| `F2` | a menu: disconnect, [import](#import-from-netbox), [master password](#the-master-password) |

Type to see only the rows that have the text. The list holds up to 1000 sessions.

A `/` in the name of a session makes folders: `work/box` is `box` in the folder `work`. A folder is there as long as a session is in it.

## The session form

The form has five pages. `Ctrl+PgDn` and `Ctrl+PgUp` turn them. What the protocol does not use is dim.

| Page | Field | What it takes |
|---|---|---|
| Session | Name | 1 to 200 characters |
| | Protocol | SFTP, [SCP](#servers-with-scp-only) or [FTP](#ftp) |
| | Host | the name or address of the server |
| | Port | 22, or 21 for FTP; empty means the port of your `ssh` configuration, and 21 for FTP |
| | User | may be empty; FTP and a saved password need one |
| | Password, Save password | see [Saved passwords](#saved-passwords) |
| | Key file | may be empty; a file of this machine; not for FTP |
| Directories | Remote folder | may be empty; a path of the server that begins with `/` |
| | Local folder | may be empty; the other panel goes there when the session connects |
| Connection | Time limit | seconds for each answer of the server while the session opens |
| | Keep-alive | after so many quiet seconds `ssh` asks the server for a sign of life; 0 is off |
| | Passive mode | FTP only: ConNAV opens the connection for the data, not the server |
| SSH | Compression | `ssh` compresses what it sends |
| | Try the agent | `ssh` may ask your agent for keys |
| FTP | TLS | see [FTP](#ftp) |

The form says what a field does not take. "OK" keeps the session, "Connect" keeps it and connects. There is no field for other options of `ssh`: your `ssh` configuration for the host applies.

A session that is connected keeps its name, protocol, host, user, port, key file, TLS and passive mode. Disconnect it to change them. The other fields can be changed, and hold from the next connect on.

## Connect and disconnect

- Pick the session in the list or in the list of [locations](places.md#locations), or type `sftp:<name>` or `sftp:<name>/<path>`.
- `Escape` gives up while ConNAV connects.
- To disconnect, press `F2` in the list and choose "Disconnect", or use "Disconnect a session" in the Commands menu. The list of locations has it too.

Nothing connects by itself. A panel that was on a site at the last run shows "Not connected"; `Enter` connects. A session stays open when no panel shows the site any more. The right end of the [key bar](panels.md#key-bar) names the sessions that are connected. Quitting ends all sessions.

In a path a session is one word, made of the last part of its name. When you give a session another name, places in the [hotlist](places.md#hotlist) and the [history](places.md#folder-history) that have the old word do not find it any more.

## What ssh asks

`ssh` signs in with your keys and your agent. When it asks something, ConNAV shows the question:

- a password or a passphrase, in a field that does not show it
- whether to trust the key of a host; No is the default, and ConNAV never answers this by itself
- anything else, such as a one-time code

This needs OpenSSH 8.5 or later. With an older one, keys and the agent work, and a question ends the connect.

## Saved passwords

There are two ways to save a password. Both put it into a file that is encrypted under your [master password](#the-master-password).

- "Save password" in the form saves what you typed at once, before the server has seen it. The form never shows a saved password. What you type takes its place; without the tick the saved one is deleted.
- "Save in the secret store" in the question for a password saves it only when the server took it. It is not saved when the server also asked for something else, such as a one-time code.

Without "Save password", "Connect" uses what you typed once and keeps it nowhere.

A saved password belongs to the protocol, the user, the host and the port. SFTP and SCP count as one protocol. Sessions with the same ones share it. When you change one of these, the saved password does not go to the new address. It is deleted, unless another session has it too. When you remove the last session that has it, it is deleted as well.

A saved password is given once in a connect. When the server does not take it, ConNAV asks you and does not try it again.

## The master password

You choose it when you save the first password. ConNAV asks for it once in a run, when it needs a saved password. It is stored nowhere: if you forget it, the saved passwords are lost, and the sessions stay.

The menu of the list (`F2`) has:

- Change the master password
- Lock the saved passwords: ConNAV asks for the master password again
- Delete all saved passwords: the way out when you forgot the master password

## Import from NetBox

"Import from NetBox" in the menu of the list (`F2`) reads a session file that NetBox exported (`*.netbox`, version 2.0 or later). ConNAV shows what is in the file and marks what it cannot take, such as WebDAV and S3. Nothing is connected.

- For a name that is in the list already you choose: a number behind the new name, replace, or leave out.
- Passwords go into the encrypted file. ConNAV asks for the master password, or imports without the passwords.
- A password is not taken when one is saved for that account already, or when a master password of NetBox protects it.
- Tunnels, proxies and other settings that ConNAV does not have are left out. The message at the end names them.
- `ssh` cannot use a key file of the kind `.ppk`. It needs a key as OpenSSH writes it.

Passwords in a `.netbox` file are not encrypted: whoever has the file can read them. Delete it when you do not need it any more. There is no export.

## What is different on a server

- There is [no trash](files.md#the-trash): `F8` deletes for good, after a question.
- Owner and group are [numbers](attributes.md#names-of-owners).
- A program of this machine gets a private copy of a file.
- [Compare](compare.md) and [find](find.md) do not follow links there.
- A save keeps owner, group and mode where the server lets it. An access list is lost.

A link from a server is made on this machine only when it stays inside the folder that is copied.

## Commands on a site

On an SFTP or SCP site a command runs on the server, in the folder of the panel. `Ctrl+O` shows its output. When it has ended, `Enter` or `Escape` brings the panels back. One program runs at a time.

A plain `cd` moves the panel. The keys that insert names, `Ctrl+K` for paths, and the [user menu](shell.md#user-menu) do nothing there.

Each command signs in again. A saved password is given; what you type for a command is not saved.

## Remote shell

`Shift+F11` opens a shell on the server, in the folder of the panel. In [desk mode](desk.md) it has its own window.

`Ctrl+O` goes back to the panels, and the shell goes on. "End the program" in the Remote menu ends it. When no panel shows the site any more and a program still runs there, ConNAV asks: go back, or end it.

On Windows, commands and the remote shell need the OpenSSH that comes with Windows.

## Servers with scp only

For a server with a shell and `scp` but no SFTP, choose the protocol SCP in the form. It does one thing at a time. When you stop a copy to it in the middle of a large file, the session ends. Names with a line break are shown but cannot be used.

## FTP

For an FTP server, choose the protocol FTP in the form.

- With "TLS before the password (explicit)" a server that does not offer TLS is refused.
- With "none: unencrypted" ConNAV warns before every connect that the password and all files can be read on the way. A saved password is sent that way too.
- "TLS from the start (implicit)" can be chosen, but ConNAV does not support it and refuses to connect.
- The first time ConNAV shows the certificate of the server and asks. Compare the fingerprint with one from the owner of the server. A server that later shows another certificate is refused.
- When the certificate is really new, remove the session from the list and add it again.
- There is no shell, no key file, and no change of owner and group.

"""Folders of a server, through the ``ssh`` of the system.

    remote = Remote()
    entry = Site(host=HOST, user="me")          # HOST: a name ssh knows
    opened = remote.connect("box", entry)       # on a worker: it waits
    src = ListingSource(opened.start)           # sftp:box/home/me, as any folder
    remote.close("box")

A site is a name of the user's list of sites: letters, digits, ``.``, ``_``,
``@`` and ``-``. While the site has a session, its files are the locations
``sftp:<site>/<path on the server>``, and every call and every job that takes
a location takes these. ``sftp:<site>`` alone names no folder: ``Opened.start``
is where to go.

What is started is ``ssh -o NumberOfPasswordPrompts=1 [-l user] [-p port]
[-i file] -s <host> sftp``: the program by its full path (``programs.find``),
with a list of arguments, never a line for a shell. ssh reads the user's own
``~/.ssh/config`` and asks his agent; ConNAV sees no key.

A site can be of another kind (``Site.kind`` "scp"): one whose server has a
shell and ``scp`` and no SFTP. Then the arguments end with ``<host> sh``, the
session works through that shell (``rust/connav-core/src/scpshell.rs``), and
the locations are ``scp:<site>/<path>``. All that is said here holds for it
too. It is slower, one file or question at a time, and has no adding to a
file; a copy to the server that is given up in the middle of a large file ends
the session.

A site of the kind "ftp" has no ssh and no program at all: the engine connects
itself (``rust/connav-core/src/ftp.rs``), and the locations are
``ftp:<site>/<path>``. Such an entry needs a user and has no key file. ``tls``
is "explicit" (TLS before the password is sent, and no way back) or "none"
(everything can be read on the way); "implicit" is refused. Two things are
different: the question of the kind "certificate", for a server whose
certificate is given with no ``pin``, and the error ``ftp-certificate``, for
one that shows another than the ``pin``. A password is saved under another name
than that of an SSH account.

What ssh asks, it asks through ConNAV's helper program (``SSH_ASKPASS``, with
``SSH_ASKPASS_REQUIRE=force``; ``rust/connav-askpass``), which hands the
question to the engine over a channel of this user alone. The engine sorts it
by its words (``rust/connav-core/src/askpass.rs``):

* the password of this user at this host: from the secret store
  (``core.secret_store``), once in a connect. Without a saved one the user is
  asked. A second question for it in one connect gets no answer, so a wrong
  password is tried once and no account is locked by ConNAV;
* the passphrase of the key file of the entry: from the secret store, or the
  user is asked;
* the key of a host that ssh does not know, or knows another way: the user is
  asked, with the words of ssh. Nothing here answers it, and no is the answer
  that is ready;
* anything else, such as a one-time code: the user is asked, and what he
  types is kept nowhere.

A question for the user is ``State.question`` and comes from ``question``;
``answer`` takes what he says. No password is in an argument list, in the
environment of a program, in an error or in a state: a typed one goes to the
engine as an argument of ``connect`` or ``answer`` and from there to the
helper over the channel. (It is a ``str`` of the interpreter until that is
collected, which nothing here can wipe.) ``sftp-password`` is the error of a
connect whose password the server did not take; ``EngineError.reason`` says
whether it was "saved" or "typed".

This needs OpenSSH 8.5 or later (8.4 has ``SSH_ASKPASS_REQUIRE``, and from
8.5 on ssh marks what a server asks, so that a server cannot ask in the
words of ssh for what is saved; ``askpass.rs``) and the helper
beside the engine file. Without one of them ssh is started as before, with
``-o BatchMode=yes`` in the place of ``NumberOfPasswordPrompts``, and asks
nothing: a key with a passphrase that no agent holds, a host that wants a
password, and a host whose key is not known fail, and ``EngineError.detail``
is what ssh said about it, without control characters. ``Remote.mute`` says
which of the two it was.

Which ssh (``Remote._ssh``): the one ``programs.find`` finds. On Windows that
can be one of Git for Windows, MSYS2 or Cygwin, for one when ConNAV was started
from Git Bash. Such a build makes other arguments of some
(``rust/connav-core/src/sshbuild.rs``), so the ssh of Windows itself is taken in
its place when it is there and is OpenSSH 8.5 or later. Without that one a
session is still opened with the ssh that was found, but not with a key file
or a user that it could read as another one (``invalid-argument``): it would
look for another file than the one a saved passphrase is for. A command or a
shell on the server is never started through such a build
(``programs.NoProgram``, ``why`` "own_rules"): the name of a folder of the
server could be a command there.

A site entry (``Site``) holds a host, and may hold a user, a port, an identity
file and a start folder. They are checked before anything is started
(``args``, ``invalid-argument`` with the rule as the detail): a host or a user
does not begin with ``-`` and holds only letters, digits and a few signs
(host: ``. - _ :``, user: ``. _ - @ +``), a port is 1 to 65535, an identity
file is a full path of this machine without a control character, ``%`` or
``$``. It has three settings of ssh besides, each checked by the engine and given
to every ssh of the site, also to one for a command or a shell: ``compression``
(``Compression=yes``), ``keep_alive`` (``ServerAliveInterval``, whole seconds up to
3600, 0 for none) and ``agent`` (False: ``IdentityAgent=none``). With the values a
``Site`` begins with, none of them is given. There is no field for more options
of ssh. A host that needs them gets an entry in ``~/.ssh/config``, and its name
there is the host here.

The errors of ``connect`` (``EngineError.code``): ``timed-out`` (no answer in
``timeout`` seconds; the time a question waits for the user does not count),
``not-connected`` (ssh ended; ``detail`` has its words), ``sftp-password``,
``protocol`` (what came is no SFTP: a server whose shell writes a greeting, or
one that has no SFTP), ``unsupported`` (another version than 3), ``exists``
(the site is connected), and ``programs.NoProgram`` when there is no ssh.

A session that ended stays ended. ssh went away, the network did, or the
server sent what the protocol does not allow: from then on every call for the
site, and every step of a job, fails with ``not-connected``, and ``state``
says why. Nothing connects again by itself; ``connect`` is for the user to
ask for.

What a server does not have: a trash (a delete asks, or takes ``trash=False``),
the time a file was made, and a way to say that a file is still the one that
was looked at other than its size and its time in whole seconds.
``rust/connav-core/src/sftp.rs`` has the rules in full.

Owners and groups are numbers of the server. Their names come from the server
too (``rust/connav-core/src/people.rs``): its ``/etc/passwd`` and ``/etc/group``
are read over the open session, once, when a panel first shows an owner or what
the user may do with an entry (its status row does). An
entry of the kind "sftp" with ``Site.names`` has one more login while it
connects: ``ssh ... <host> sh`` is asked for the names by ``getent`` and ``id``
(and for the two files where ``getent`` says nothing) and ended before
``connect`` returns, or at once by ``leave_names``. Its questions come through ``question`` as
those of the session, whose state is "connected" by then; a password that was
typed is not given again. When it fails, the files are what is left. A name is
for the screen alone, and none is looked up on this machine.

A command or a shell on the server (``terminal``) is an ssh of its own, in a
terminal of the caller. Each has a channel of its own for its questions
(``ask_question``, ``ask_answer``), and the caller says when its process is
gone (``ask_end``). What is typed for these is never saved: nobody here sees
whether the server took it. ``rust/connav-core/src/remotesh.rs`` says how the
folder and the line get to the shell of the server unchanged.
"""
import collections

from . import engine as _engine
from . import programs

__all__ = ["TIMEOUT", "WRONG_CERTIFICATE", "WRONG_PASSWORD", "Opened", "Question", "Remote", "Site", "State",
           "Terminal"]

#: Seconds a server has for each answer while a session opens.
TIMEOUT = 30.0
#: ``EngineError.code``: the server did not take the password.
WRONG_PASSWORD = "sftp-password"
#: The same: the server shows another certificate than the ``pin``. ``detail``
#: is the SHA-256 of the one it shows.
WRONG_CERTIFICATE = "ftp-certificate"


class Site(collections.namedtuple("Site", "host user port identity start kind tls passive "
                                          "compression keep_alive agent timeout names")):
    """An entry of the list of sites. ``host``: a name ssh knows, or an
    address. ``user``, ``port`` (a number), ``identity`` (the full path of a
    key file) and ``start`` (a folder of the server) may be None. ``kind``:
    how the session works, "sftp", "scp" or "ftp", which is the scheme of the
    locations. ``tls`` ("explicit", "none") and ``passive`` (ConNAV connects
    for the data, and not the server) are of "ftp" alone, ``compression``,
    ``keep_alive`` and ``agent`` of the other two. ``timeout``: seconds the server
    has for each answer while the session opens, None for ``TIMEOUT``. ``names``,
    of "sftp" alone: one more login asks for the names of owners."""
    __slots__ = ()

    def __new__(cls, host, user=None, port=None, identity=None, start=None, kind="sftp",
                tls="explicit", passive=True, compression=False, keep_alive=0, agent=True,
                timeout=None, names=False):
        return super().__new__(cls, host, user, port, identity, start, kind, tls, passive,
                               compression, keep_alive, agent, timeout, names)

    @property
    def settings(self):
        """The settings of ssh, as the calls of the engine take them."""
        return {"compression": self.compression, "keep_alive": self.keep_alive,
                "agent": self.agent}


class Opened(collections.namedtuple("Opened", "version extensions home start")):
    """A session that opened: the version of the protocol (3; 0 for the kinds
    "scp" and "ftp", which have none), what the server says it has besides (``[(name, version), ...]``), the location of
    the folder the server starts in, and the location to go to: the start
    folder of the entry when it is a folder there, else ``home``."""
    __slots__ = ()


class Question(collections.namedtuple("Question", "id kind text save")):
    """A question of ssh for the user. ``id``: its number in its session.
    ``kind``: "password" (of the account of the session), "passphrase" (of a
    key file), "other" (anything else that is typed, and not shown while it
    is), "yesno" (the answer is "yes" or "no": the key of a host), "confirm"
    ("yes", or no answer) or "unlock" (the secret store has what ssh asks
    for, and is locked: any answer means "look again", none "go on without
    it") or "certificate" (of an FTP server: "yes", or no answer; ``text`` is
    five lines: its SHA-256, subject, issuer, first and last day). ``text``:
    the words of ssh or the server, without control characters. ``save``:
    the answer can go into the secret store."""
    __slots__ = ()


class State(collections.namedtuple(
        "State", "state version extensions messages notes home start pid code detail question")):
    """What a session is like. ``state``: "connecting", "connected" or
    "closed" (it ended by itself: ``code`` and ``detail`` say why).
    ``messages``: what ssh wrote besides, the last 64 KiB of it, without
    control characters. ``notes``: what the session left out or left behind
    (a name of a listing that can be no name, an old file that could not be
    removed after a save, words of ssh that wanted no answer, a password that
    could not be saved). ``pid``: the number of the ssh process, or one that
    tells two sessions apart.
    ``question``: the ``Question`` that waits for the user, or None."""
    __slots__ = ()

    @property
    def connected(self):
        return self.state == "connected"


class Terminal(collections.namedtuple("Terminal", "argv env ask")):
    """What a terminal starts for a command or a shell on a server: the
    argument list, with the program by its full path, what its environment has
    besides or (None) has not, and the number of the channel for its
    questions; None: ssh asks in the terminal."""
    __slots__ = ()


class Remote(object):
    """The sessions of one engine (default: the engine of the process).
    ``connect`` and ``connect_with`` wait for the server, and ``close`` for
    the end of ssh (a moment): not for the loop thread. The sessions end with
    the engine."""

    def __init__(self, engine=None):
        self.core = _engine.load()
        self.engine = engine if engine is not None else _engine.get()
        #: site -> why the ssh of its last ``connect`` could ask nothing:
        #: ``("helper", None)``, the helper program is not built, or
        #: ``("version", what ssh says of itself)``, it is older than 8.5.
        self.mute = {}

    def args(self, entry, ask=False):
        """The arguments of ssh for the entry, a ``Site``. ``ask``: for a
        session that may be asked something through the helper. Starts
        nothing and looks nothing up. Raises ``EngineError``
        (``invalid-argument``) for a field that may not be what it is. An entry
        of the kind "ftp" is checked and has none."""
        if entry.kind == "ftp":
            self.core.ftp_check(entry.host, entry.user or "", entry.port, entry.tls)
            return []
        return self.core.sftp_args(entry.host, entry.user, entry.port, entry.identity, ask,
                                   entry.kind, **entry.settings)

    def items(self, entry):
        """``(password, passphrase)``: the names the secret store has for the
        password of the account of the entry and for the passphrase of its
        key file, each None when the entry has none."""
        if entry.kind == "ftp":
            return self.core.ftp_item(entry.host, entry.user or "", entry.port), None
        return self.core.sftp_items(entry.host, entry.user, entry.port, entry.identity)

    def helper(self):
        """The full path of the helper program for the questions of ssh, None
        when it is not built. Waits for the disk."""
        path = _engine.helper_path()
        try:
            programs.check(self.engine, path)
        except programs.NoProgram:
            return None
        return path

    def version(self, program):
        """``(text, number)`` of what the ssh at the full path ``program``
        says with ``-V``: the first line of it, and ``(major, minor)`` of
        OpenSSH or None. The program is asked once while the engine lives.
        Raises ``EngineError``."""
        return self.core.ssh_version(self.engine, program)

    def _askable(self, program):
        """``(helper, version, None)`` when the ssh at ``program`` can ask
        through the helper, else ``(None, version, why)``, as ``mute`` has it."""
        helper, said, number = self.helper(), None, None
        if helper is None:
            return None, None, ("helper", None)
        try:
            said, number = self.version(program)
        except self.core.EngineError:
            pass
        if number is None or number < self.core.SSH_OLDEST:
            return None, number, ("version", said)
        return helper, number, None

    def _ssh(self, terminal=False):
        """``(program, kept)``: the full path of the ssh to start (see the
        module text), and whether it gets its arguments as they are.
        ``terminal``: for a command or a shell on the server, where only such
        a one will do. Raises ``programs.NoProgram``."""
        found = programs.find(self.engine, "ssh")
        build = self.core.ssh_build(self.engine, found)
        # (a session with a program that does not say what it is fails or
        # works as it always did; the engine looks into its file too)
        if build is None or build == "unknown" and not terminal:
            return found, True
        own = programs.system_ssh(self.engine)
        if own is not None and self.core.ssh_build(self.engine, own) is None:
            number = self.version(own)[1]
            if number is not None and number >= self.core.SSH_OLDEST:
                return own, True
        if terminal:
            raise programs.NoProgram(found, "own_rules")
        return found, False

    def connect(self, site, entry, timeout=None, password=None, save=False, pin=None):
        """Start ssh for the entry and open the session ``site``; an
        ``Opened``. The entry is checked first. ``password``: what the user
        typed for this connect, given in the place of a saved one; ``save``:
        put it into the secret store when the session has opened. ``pin``: the
        SHA-256 of the certificate the user took for this FTP server.
        ``timeout``: by default that of the entry. Raises ``EngineError`` (see
        the module text) and ``programs.NoProgram``."""
        if timeout is None:
            timeout = TIMEOUT if entry.timeout is None else entry.timeout
        if entry.kind == "ftp":
            return Opened(*self.core.ftp_open(
                self.engine, site, entry.host, entry.user or "", port=entry.port,
                tls=entry.tls, passive=entry.passive, start=entry.start, timeout=timeout, pin=pin,
                password=password, save=save))
        args = self.args(entry)
        program, kept = self._ssh()
        if not kept:
            self.core.ssh_args_kept(args)
        helper, number, why = self._askable(program)
        if why is not None:
            self.mute[site] = why
        else:
            self.mute.pop(site, None)
        return self.connect_with(site, program, self.args(entry, helper is not None),
                                 start=entry.start, timeout=timeout, helper=helper, version=number,
                                 entry=entry, password=password, save=save,
                                 names=self._by_command(entry, helper is not None))

    def _by_command(self, entry, ask):
        """``(program, args, version)`` of the one more login for the names of
        owners, or None: the entry does not want it, or there is no ssh that a
        shell of the server is started with. ``ask``: the session may be asked
        something; ``version`` is None when this login may not."""
        if not entry.names or entry.kind != "sftp":
            return None
        try:
            program, _kept = self._ssh(terminal=True)
        except programs.NoProgram:
            return None
        helper, number, _why = self._askable(program) if ask else (None, None, None)
        return (program, self.args(entry._replace(kind="scp"), helper is not None),
                None if helper is None else number)

    def connect_with(self, site, program, args, start=None, timeout=TIMEOUT, helper=None,
                     version=None, entry=None, password=None, save=False, saved=True,
                     names=None):
        """Open the session ``site`` over the program at the full path
        ``program``, started with the list ``args``: any program that speaks
        SFTP on its input and output, or is a shell there when ``entry`` is of
        the kind "scp". ``helper``: the full path of the helper
        program; the session may be asked something then, ``args`` are those
        of ``args(entry, True)``, ``version`` is what ``version(program)``
        gave, and ``entry`` the ``Site`` whose user, host and key file the
        questions name. ``saved``: take what the secret store has. ``names``:
        ``(program, args, version)`` of the one more login for the names of
        owners, with the program and what it is started with as here."""
        more = {} if entry is None else {"kind": entry.kind, "user": entry.user}
        if names is not None:
            more["names"] = names
        if helper is not None:
            more.update(helper=helper, version=version, host=entry.host,
                        port=entry.port, identity=entry.identity, password=password, save=save,
                        saved=saved)
        return Opened(*self.core.sftp_open(self.engine, site, program, list(args), start=start,
                                           timeout=timeout, **more))

    def question(self, site, seen=0, wait=0.0):
        """The ``Question`` that waits for the user in the session ``site``
        and has a higher id than ``seen``: at once, or when one comes within
        ``wait`` seconds. None: none came. With a ``wait`` not for the loop
        thread."""
        found = self.core.sftp_question(self.engine, site, seen, wait)
        return None if found is None else Question(*found)

    def answer(self, site, id, answer=None, save=False):
        """The user's answer to the question ``id`` of the session ``site``:
        a text, or None for "no answer". ``save``: into the secret store when
        the session has opened. False: that question waits no more. Raises
        ``EngineError`` (``invalid-argument``) for an answer the question
        does not take; it waits on."""
        return self.core.sftp_answer(self.engine, site, id, answer, save)

    def leave_names(self, site):
        """End the one more login for the names of owners (``Site.names``), and
        that alone: its ssh goes and asks nothing more, the ``connect`` that
        waits for it returns the open session, and the files of the server
        say the names. False: none went on. Not for the loop thread: it waits
        until the ssh is gone."""
        return self.core.sftp_leave_names(self.engine, site)

    # ---- a command or a shell on the server ---------------------------------------
    def terminal(self, entry, folder, line=None, saved=True):
        """A ``Terminal`` for the ``line`` of the user, or for a shell of his
        (None), in ``folder``, a full path of the server of ``entry``.
        ``saved``: give ssh what the secret store has for the entry. Starts
        nothing but ``ssh -V``. Waits for the disk. Raises ``EngineError``
        (``invalid-argument``: the entry; ``invalid-name``, ``unsupported``:
        the folder or the line goes into no command) and
        ``programs.NoProgram`` (``why`` "own_rules": see the module text)."""
        self.args(entry)
        program, _kept = self._ssh(terminal=True)
        helper, number, _why = self._askable(program)
        return self.terminal_with([program], entry, folder, line, helper, number, saved)

    def terminal_with(self, command, entry, folder, line=None, helper=None, version=None,
                      saved=True):
        """``terminal`` with the program ``command``, a list that begins with
        a full path; the arguments of ssh follow it. ``helper``, ``version``,
        ``saved``: as for ``connect_with``."""
        who = dict(user=entry.user, port=entry.port, identity=entry.identity)
        ask = helper is not None
        if line is None:
            args = self.core.ssh_shell_args(entry.host, folder, ask=ask, **who, **entry.settings)
        else:
            args = self.core.ssh_exec_args(entry.host, folder, line, ask=ask, **who,
                                           **entry.settings)
        # what this process has of these is for another ssh
        env, number = {"SSH_ASKPASS": None, "SSH_ASKPASS_REQUIRE": None,
                       "SSH_ASKPASS_PROMPT": None}, None
        if ask:
            number, more = self.core.ssh_ask_begin(self.engine, helper, version, entry.host,
                                                   saved=saved, **who)
            env.update(more)
        return Terminal(list(command) + args, env, number)

    def ask_question(self, ask, seen=0, wait=0.0):
        """``(listens, question)`` for the channel ``ask``: a ``Question`` as
        from ``question``, or None. ``listens`` False: nobody has to ask
        again, no question of this ssh gets an answer any more."""
        listens, found = self.core.ssh_ask_question(self.engine, ask, seen, wait)
        return listens, None if found is None else Question(*found)

    def ask_answer(self, ask, id, answer=None):
        """The user's answer to the question ``id`` of the channel ``ask``, as
        ``answer``."""
        return self.core.ssh_ask_answer(self.engine, ask, id, answer)

    def ask_hang_up(self, ask):
        """The caller ends the ssh of the channel ``ask`` now: no answer more, and
        not a word to its helper before ``ask_end``. (ssh sends an empty answer to
        the server for a helper that gave none.)"""
        self.core.ssh_ask_hang_up(self.engine, ask)

    def ask_password(self, ask):
        """``(given, again)``: what the ssh of the channel ``ask`` got for the
        password of the account. ``given``: "saved", "typed", or "same", typed
        while the saved one was not to be given, and the same as that.
        ``again``: it asked for it once more, so the server did not take it.
        None: it got none."""
        return self.core.ssh_ask_password(self.engine, ask)

    def ask_end(self, ask):
        """The ssh of the channel ``ask`` is gone, and the channel goes. Not
        before: a process that asks must not find somebody else at its name.
        Waits a moment."""
        return self.core.ssh_ask_end(self.engine, ask)

    def close(self, site):
        """End the session and its program. False: the site had none."""
        return self.core.sftp_close(self.engine, site)

    def state(self, site):
        """A ``State``, or None when the site has no session."""
        found = self.core.sftp_state(self.engine, site)
        if found is None:
            return None
        asked = found[10]
        return State(*found[:10], question=None if asked is None else Question(*asked))

    def sites(self):
        """The sites that have a session, also one that ended."""
        return self.core.sftp_sites(self.engine)

    def location(self, site):
        """Where to go on a site that is connected: ``Opened.start``. None
        without an open session."""
        state = self.state(site)
        return state.start if state is not None and state.connected else None

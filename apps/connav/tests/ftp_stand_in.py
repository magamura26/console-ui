"""An FTP server for the tests: threads of the test on 127.0.0.1, on a port the
system picks, with a few files in memory. It serves one user, notes every line
it hears, and ends with ``close``.

    server = Server(tls=ONE)            # ``tls``: a PEM file, or None
    server.port, server.lines, server.files

Its certificates are those of the tests of the engine, made up for them."""
import os
import socket
import ssl
import threading

CERTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "rust",
                     "connav-core", "tests", "ftp_certs")
ONE, TWO = (os.path.normpath(os.path.join(CERTS, name)) for name in ("one.pem", "two.pem"))
HERE = "127.0.0.1"
#: Another address of this machine, from which a stranger connects.
STRANGER = "127.0.0.2"
FEAT = "MLST type*;size*;modify*;", "REST STREAM", "SIZE", "MFMT", "EPSV"


def sha(pem):
    """The SHA-256 of the certificate in a PEM file."""
    import hashlib
    with open(pem, encoding="ascii") as f:
        said = f.read()
    said = said[said.index("-----BEGIN CERTIFICATE"):]
    end = "-----END CERTIFICATE-----"
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(said[:said.index(end) + len(end)])).hexdigest()


class Server:
    def __init__(self, password, tls=None, stranger=False):
        self.password, self.tls, self.stranger = password, tls, stranger
        #: {path: bytes, or None for a folder}
        self.files = {"/": None, "/home": None, "/home/sub": None,
                      "/home/a.txt": b"from the server\n"}
        self.lines = []                 # every command
        self.refused = None             # was the stranger let in?
        self._ends = False
        self._listener = socket.create_server((HERE, 0))
        self._listener.settimeout(0.05)
        self.port = self._listener.getsockname()[1]
        self._threads = [threading.Thread(target=self._run, daemon=True)]
        self._threads[0].start()

    def close(self):
        self._ends = True
        for thread in self._threads:
            thread.join(20)
        self._listener.close()

    def said(self, word):
        """The lines that begin with ``word``."""
        return [line for line in self.lines if line.split(" ")[0] == word]

    def _run(self):
        while not self._ends:
            try:
                peer, _at = self._listener.accept()
            except (TimeoutError, socket.timeout):
                continue
            thread = threading.Thread(target=self._talk, args=(peer,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _talk(self, peer):
        peer.settimeout(20)
        talk = _Talk(self, peer)
        try:
            talk.run()
        except OSError:
            pass
        finally:
            talk.peer.close()           # (with TLS it is another object)


class _Talk:
    def __init__(self, server, peer):
        self.server, self.peer = server, peer
        self.context, self.protects = None, False
        self.data, self.cwd, self.rest, self.old = None, "/home", 0, None

    def say(self, line):
        self.peer.sendall((line + "\r\n").encode())

    def run(self):
        self.say("220 a server of a test")
        while True:
            line = b""
            while not line.endswith(b"\r\n"):
                got = self._byte()
                if not got:
                    return
                line += got
            line = line[:-2].decode("utf-8", "replace")
            self.server.lines.append(line)
            word, _blank, rest = line.partition(" ")
            getattr(self, "do_" + word.lower(), self.none)(rest)

    def _byte(self):
        while not self.server._ends:
            self.peer.settimeout(0.1)
            try:
                return self.peer.recv(1)
            except (TimeoutError, socket.timeout):
                continue
            finally:
                self.peer.settimeout(20)
        return b""

    def none(self, _rest):
        self.say("502 no such thing")

    def path(self, said):
        said = said if said.startswith("/") else self.cwd + "/" + said
        return "/" + "/".join(part for part in said.split("/") if part)

    def there(self, said, folder=False):
        path = self.path(said)
        if path in self.server.files and (self.server.files[path] is None) == folder:
            return path
        self.say("550 it did not work")
        return None

    # ---- the start -------------------------------------------------------------------
    def do_auth(self, _rest):
        if self.server.tls is None:
            self.none("")
            return
        self.say("234 go on")
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.server.tls)
        self.peer = self.context.wrap_socket(self.peer, server_side=True)

    def do_pbsz(self, _rest):
        self.say("200 fine")

    def do_prot(self, _rest):
        self.protects = True
        self.say("200 fine")

    def do_user(self, _rest):
        self.say("331 a password is needed")

    def do_pass(self, rest):
        self.say("230 welcome" if rest == self.server.password else "530 that is wrong")

    def do_feat(self, _rest):
        self.say("211-this:\r\n" + "".join(" %s\r\n" % one for one in FEAT) + "211 end")

    def do_type(self, _rest):
        self.say("200 fine")

    do_noop = do_opts = do_type

    def do_pwd(self, _rest):
        self.say('257 "%s"' % self.cwd)

    def do_cwd(self, rest):
        path = self.there(rest, True)
        if path is not None:
            self.cwd = path
            self.say("250 fine")

    # ---- the data connection -----------------------------------------------------------
    def do_epsv(self, _rest):
        self.data = socket.create_server((HERE, 0))
        self.say("229 here (|||%d|)" % self.data.getsockname()[1])

    def do_port(self, rest):
        parts = rest.split(",")
        self.data = (".".join(parts[:4]), int(parts[4]) * 256 + int(parts[5]))
        self.say("200 fine")

    def connection(self):
        data, self.data = self.data, None
        if isinstance(data, tuple):
            if self.server.stranger:
                self.server.refused = _stranger(data)
            peer = socket.create_connection(data, 20)
        else:
            data.settimeout(20)
            peer = data.accept()[0]
            data.close()
        peer.settimeout(20)
        return self.context.wrap_socket(peer, server_side=True) if self.protects else peer

    def send(self, data):
        self.say("150 here it comes")
        peer = self.connection()
        try:
            peer.sendall(data)
            if self.protects:
                peer = peer.unwrap()
            self.say("226 all of it")
        except OSError:
            self.say("426 it was closed")
        finally:
            peer.close()

    def facts(self, path, name):
        data = self.server.files[path]
        return "type=%s;size=%d;modify=20260102030405; %s" % (
            "dir" if data is None else "file", len(data or b""), name)

    def do_mlsd(self, rest):
        path = self.there(rest, True)
        if path is not None:
            base = path.rstrip("/") + "/"
            self.send("".join(
                self.facts(one, one[len(base):]) + "\r\n" for one in sorted(self.server.files)
                if one.startswith(base) and one != base
                and "/" not in one[len(base):]).encode())

    def do_mlst(self, rest):
        path = self.path(rest)
        if path in self.server.files:
            self.say("250-this:\r\n %s\r\n250 end" % self.facts(path, path))
        else:
            self.say("550 it did not work")

    def do_rest(self, rest):
        self.rest = int(rest)
        self.say("350 go on")

    def do_retr(self, rest):
        at, self.rest = self.rest, 0
        path = self.there(rest)
        if path is not None:
            self.send(self.server.files[path][at:])

    def do_stor(self, rest):
        self.say("150 go on")
        peer, parts = self.connection(), []
        while True:
            got = peer.recv(65536)
            if not got:
                break
            parts.append(got)
        peer.close()
        self.server.files[self.path(rest)] = b"".join(parts)
        self.say("226 I have it")

    def do_size(self, rest):
        path = self.there(rest)
        if path is not None:
            self.say("213 %d" % len(self.server.files[path]))

    def do_mfmt(self, rest):
        self.say("213 Modify=%s; %s" % tuple(rest.split(" ", 1)))

    # ---- changes -----------------------------------------------------------------------
    def do_rnfr(self, rest):
        self.old = self.path(rest)
        self.say("350 go on" if self.old in self.server.files else "550 it did not work")

    def do_rnto(self, rest):
        self.server.files[self.path(rest)] = self.server.files.pop(self.old)
        self.say("250 fine")

    def do_dele(self, rest):
        path = self.there(rest)
        if path is not None:
            del self.server.files[path]
            self.say("250 gone")


def _stranger(at):
    """Connect to ``at`` from another address of this machine, and say
    something. True: it was refused or closed without a byte."""
    try:
        with socket.create_connection(at, 5, (STRANGER, 0)) as peer:
            peer.sendall(b"type=file;size=1; from-a-stranger\r\n")
            return peer.recv(1) == b""
    except OSError:
        return True

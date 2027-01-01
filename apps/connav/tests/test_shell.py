"""The command line, the shell behind the panels, and the user menu.

The shell of these tests is a real one: cmd.exe on Windows, elsewhere the one
of the tests' environment (``ShellCase.SHELL``). Every wait is bounded, and
every screen closes its shell. What a command line gives to a program is
written down by a small Python script (``ShellCase.log``).
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import unittest
import zipfile
from unittest import mock

import connav_support as support
from connav_support import core
from screen_support import ScreenCase

from console_ui.screen import display_width
from console_ui.vt import Vt

from apps.connav import text
from apps.connav.core import places as ways
from apps.connav.core import shells, state
from apps.connav.features import _console, _prompt, deskmode, options, usermenu
from apps.connav.features.shell import CommandHistory
from apps.connav.ui.cmdline import CommandLine

WINDOWS = support.WINDOWS
CMD = shells.CmdShell("C:\\Windows\\System32\\cmd.exe")
SH = shells.PosixShell("/bin/sh")

#: Names anybody can give a file, on every system or on POSIX only.
NAMES = ["plain.txt", "two words", "  two blanks", "it's", "a&b", "a & b & c", "100%", "%CONNAVX%",
         "a%CONNAVX%b %CONNAVX%", "2", "007", "car^et", "^", "$(echo x)", "`echo x`",
         "$CONNAVX", "-rf", "- x", "--", "+", "+x y", "@list", "@", "a;b", "a,b=c", "(x)", "a)b", "@x", "~", "#x", "a+b", "{a,b}",
         "[a]", "\u00e1rv\u00edz t\u0171r\u0151", "\u65e5\u672c", "\U0001f600 x", "\u00a0x"]
POSIX_NAMES = ["hi!", "!CONNAVX!", "+!x", "con", "dot.", "blank ", "     ", 'a"b', "a|b", "a\\b", "end\\", "a\nb", "tab\tx", "\x1b[31m", "*", "?", "<x>",
               "a\udcffb", "'", "'\"'", "\\"]
#: What may stand before a name, for a shell of the sh family and for cmd.
FIT = (
    (SH, ("", "a ", "'a b' ", "\\\\", '"a" ', "echo \"a b\" ", "ls 'x' ", "(cd x; ls ", "a <(cat ",
          "'$(' ", "'`' ", "\\$\\( ", '"\\$(\\`" ', '"cost $" ', "echo $HOME ", '"$HOME" ', "a > ",
          "echo hi! ", "[ x != ", "a \\#", "a#b ", "ls *.[ch] ", "find -exec x {} ", "~/",
          "'<<' ", '"a # b" ', "a;b&&c|d ", "'!x' ", "echo a^b ", "echo eval ", "eval x; ls ",
          "sh ", "bash -x ", "sudo ls -s ", "sudo rm ", "env A=1 vim ", "a >eval ", "echo sh -c ",
          "$EDITOR ", "time ls ", '"$EDITOR" ', "$EDITOR $X ", "$MAKE all ", "$1 cat a -exec ", "env a.b=1 cp ",
          "env -- a.b=1 cp ", "sudo A=1 -u me cp ", "xargs env A=1 cp ", "xargs $1 cp ", "find $X -cnewer ",
          "find $X -exec cp -t ", "env pro", "doas -- cp ", "~/bin/prog ",
          "nice cp ", "nice -n 5 cp ", "nice -5 cp ", "nice -n5 cp ", "nohup cp $X.o ", "time -p cp ",
          "command -p cp ", "builtin cd ", "exec -a x cp ", "timeout 5 cp ", "timeout -s INT -k 5 9 cp ",
          "timeout --signal=INT 5 cp ", "stdbuf -oL cp ", "stdbuf -o L -e0 cp ", "ionice -c 2 -n 0 cp ",
          "ionice -c3 cp ", "chrt -r 5 cp ", "taskset -c 0-3 cp ", "taskset 0x3 cp ",
          "setarch x86_64 -R cp ", "setarch -R cp ", "linux64 cp ", "linux32 -R cp ",
          "prlimit --nofile=5 cp ", "sudo -u me cp ", "sudo -nu me cp ", "sudo -- cp ",
          "sudo --user=me A=1 cp ", "doas -u me cp ", "env -i A=1 -u B cp ", "env -u B cp ",
          "sudo nice -n 5 env A=1 cp ", "nohup ", "nice -n ", "timeout ", "sudo -u ", "sudo --user=",
          "make X=", "export X ", "compgen -f ", "docker ps ", "docker cp ", "adb push ", "echo ssh ",
          "[[ -n ']]' ]] && cp ", "find $X -name ", "find . -name '*.c' -newer ", "xargs -I{} cp {} ",
          # the word after the only redirection that is read twice has ended, or it is another one
          "ls 2>&1 ", "ls >&2 ", "ls >& log ", "ls >& log; cat ", "ls >", "ls >>", "ls &>", "ls &>>",
          "ls <&", "ls >|", "ls 2>", "ls <>", ">", "ls & ", "ls >&2 | wc ", "ls >&$X ",
          "setpriv ls ", "jobs ", "choom -p ", "/lib/ld.so ls ", "ls ld.so -c ", "sh x.sh read ",
          "sh -o posix x.sh ", "bash ~/x.sh ", "setsid ~/bin/x ",
          "wait -n ", "printf %s ", "echo ]] " "xargs rm | cat ", "a && b ", "xargs ", "xargs rm ",
          # behind the text that a shell runs come arguments
          "sh -c 'x \"$1\"' _ ", "sh -c 'x' ", "bash -lc 'x' ", "bash -eo pipefail -c 'x' _ ",
          "bash -c -o pipefail 'x' _ ", "find -exec sh -c 'x' _ ", "xargs sh -c 'x' _ ",
          "sudo -u me sh -c 'x' _ ", "dash -c 'x' _ ", "ash -c 'x' _ ", "ksh -c 'x' _ ",
          "mksh -c 'x' _ ", "zsh -c 'x' _ ", "flock f prog ", "fish script ",
          "$1 cat ", "echo $1 eval ", "for i in $1 eval ",
          "sh $HOME/x.sh ", "bash -c $X _ ", "bash -co pipefail 'x' ", "bash --norc -c 'x' _ ", 'sh "$HOME/x.sh" ', "sh x.sh $X ", "sh -c 'x' $Y ", "ls *.c ",
          "sh script -x ", "[ 1 -eq 1 ] && x ", "[ -n x -a ", "[[ -n x ]] && prog ",
          "[[ -n x && 1 -eq 2 ]] || prog ", "[[ -n x ]]; ")),
    (CMD, ("", "a ", '"a b" ', "a^^", '"^" ', "it's ", "\\", "copy ", "a & b ", "(a ", "100% ",
           "for %i in (a b) do copy %i ", "echo $(", "`", '"50"^% ', "copy 100% C:\\x ",
           '"50"^%" x" C:\\y ', "forfiles /p ", "sh x ", 'sh -c "x" _ ', "for %i in (a) do sh ",
           "(for %i in (a b) do (copy ", "out\\", '"a b"', '/o:', "prog --x=", "echo call ", "call x & copy ", "callx ", "a > call ", "cmdkey ",
           "if exist x copy ", "type cmd.txt ", "call x | more ")))
#: And where a name can be read in another way than ``word`` wrote it for.
UNFIT = (
    (SH, ("'", '"', "a \\", "it's ", "`cat ", "$", '"$(cat ', "$'it\\'s ", "$(cat ", 'echo "$(basename "',
          '"${x:-"', "echo `", 'echo `date` ', "echo ${x ", "echo ${x} ", "$((1+", '"$((', "$[", '"$[',
          "cat <<EOF ", "cat <<< ", 'echo $"', 'echo $"x" ', "$'x' ", "((", "for ((", "a=(", "f() ",
          "$HOME", '"x"$a', "$1", "$?", "a[", "[", "$a[1] ", '"$a[', "{a,", "x{", "~", "a=~", "!",
          "echo !x ", "echo !! ", '"hi!" ', "^a^b ", "# ", "ls # ", "=",
          # an expansion with something beside it can be any command
          "$1eval ", "eval$E ", '$E"eval" ', "'ev'al$* ", "$HOME/bin/x ", '"$E"val ', "a$1 ", "ev{a,b}l ",
          "nice $1eval ", "find -exec $1eval ", "sudo $1x ", "$1 $2eval ", "ev?l ", "~$X/a ",
          # and these run the command among their arguments
          "nice eval ", "nice -n 5 sh -c ", "nice -5 sh -c ", "nohup nice sh -c ", "time -p eval ",
          "exec -a x sh -c ", "timeout -s INT 5 sh -c ", "timeout -k 5 9 sh -c ", "stdbuf -oL sh -c ",
          "stdbuf -o L sh -c ", "ionice -c 2 sh -c ", "ionice -c2 -n0 sh -c ", "chrt -r 5 sh -c ",
          "taskset -c 0 sh -c ", "taskset 1 sh -c ", "setarch x86_64 sh -c ", "setarch x86_64 -R sh -c ",
          "setarch -R sh -c ", "linux64 sh -c ", "linux32 sh -c ", "prlimit --nofile=5 sh -c ",
          "sudo -u me sh -c ", "sudo -nu me sh -c ", "sudo --user=me sh -c ", "sudo -- eval ",
          "doas sh -c ", "doas -u me sh -c ", "doas -s ", "env -u X sh -c ", "env - sh -c ",
          "sudo A=1 sh -c ", "command builtin eval ", "nice A=1 let ",
          # a variable that can be "sudo", "sudo -u" or a shell
          "$SUDO -u me ssh host ", "$SUDO -n eval ", "$PREFIX -x sh -c ", "$X sh -c ", '"$X" env sh -c ',
          "$X -- sh -c ", "$EDITOR -n ", '"$X" -', "$X me sh -c ", "$X me ssh h ", "$X a.b=1 sh -c ",
          "$1 cat $X/a ", "$1 me ev{al,} ", "$X me env -i A=1 B=", "$X A x=", "$X me -c ", "A=1 $X -n ",
          "$X $Y -n ", "xargs $SHELL -c ", 'setsid "$SHELL" -lc ', "find -exec $SHELL -c ", "xargs $ENV A=",
          # NAME=VALUE for a program is more than for the shell
          "env a.b=1 sh -c ", "env my-var=1 ssh x ", "env -i a.b=1 sh -c ", "env =1 sh -c ", "env -- a.b=1 sh -c ",
          "env -- A=1 sh -c ", "env -- -u x ", "sudo a.b=1 sh -c ", "sudo A=1 -u me sh -c ", "sudo -- a.b=1 sh -c ",
          "doas a.b=1 sh -c ", "sudo -u me a.b=1 env c.d=2 sh -c ", "env a.b=", "env -- x=", "sudo a.b=",
          "env a$X=1 sh -c ", "env a.b=1 $X sh -c ", "env ./a=b sh -c ", "sudo /a=b/ssh h ", "sudo A=1 -Z x ",
          "nohup env a.b=1 sh -c ", "xargs env a.b=1 sh -c ", "xargs env x=", "setsid sudo a.b=", "-x sh ",
          # behind an option that is not known here
          "nice -x 5 ", "sudo -Z x ", "sudo --what x ", "timeout --what 5 cp ", "env --split-string=x ",
          "nice -n $X cp ", "sudo $X cp ", "timeout $X cp ", "sudo -", "sudo -n", "setsid command ev{al,} ", "xargs ev{a..a}l ", "env -i", "timeout -- $X cp ", "setarch aarch64 sh -c ", "chrt -p ", "prlimit -n cp ",
          # and more of them
          "sg x ", "sg x -c ", "compgen -W ", "compgen -C ", "compgen -bW ", "complete -C ", "autossh x ",
          "slogin x ", "dbclient x ", "sshpass -p x ssh y ", "torsocks x ", "adb shell ", "adb -d shell ls ",
          "adb exec-out ", "tmux new ", "tmux ", "xterm -e ", "uxterm -e ", "urxvt -e ", "konsole -e ",
          "gnome-terminal -- ", "docker exec x ", "docker run x ", "podman exec x ", "podman run x ",
          "docker compose exec x ", "hyperfine ", "hyperfine -N ", "wait -np ", "printf -vx",
          # the value of an assignment
          "x=", "PS4=", "PS4=a:", "x+=", "x[1]=", "BASH_ENV=", "A=1 B=", "a; x=", "if x=", "env x=",
          "sudo x=", "env -i A=1 x=", "nohup env x=", "$EDITOR a=", "export x=", "readonly x=", "declare -i x; x=",
          '[[ -n "]]" && -v ', "[[ -n ']]' && -v ", "[[ -n \\]] && -v ",
          # read as a command once more
          "eval ", "eval 'x' ", "ev\"al\" ", "\\eval ", "a; eval ", "a && x=1 eval ", "(eval ",
          "if eval ", "! eval ", "a | { eval ", "2>x eval ", ">x eval y ", "eval >|x ", "eval 2>&1 ",
          "a &>x eval ", "sh -c ", "/bin/sh -c ", "bash -lc ", "bash --norc -c ", "zsh -fc ",
          "bash -c -O extglob ", "bash -O extglob -c ", "$SHELL -c ", "su -c ", "su x -c ", "ssh ", "ssh x ls ", "xargs sh -c ", "watch ",
          "sh -c 'x '", "sh -c x\\ ", "sh -c x", "bash -c -o pipefail ", "bash -co ",
          "script -c ", "script -c 'x' ", "flock f -c ", "flock f -c 'x' ", "su - me -c 'x' _ ",
          "runuser me -c 'x' _ ", "csh -c 'x' _ ", "tcsh -c 'x' ", "fish -c 'x' ", "yash -c 'x' _ ",
          "$SHELL -c 'x' _ ", "pwsh -c ", "pwsh -c Get-Content ", "pwsh -Command x ", "pwsh ",
          "powershell -c x ", "env pwsh -c x ",
          # a word that can be nothing: the next one is the command, or the script
          "$1 eval ", '"$@" eval ', "{,} eval ", "*.zz eval ", "A=1 $1 eval ", "$1 A=1 let ",
          "$1 [ -v ", "command $1 eval ", "bash -c $X ", "bash -c {,} ", "bash -co pipefail ",
          "bash -c *.zz ", "sh $X ", "sh -x $X ", "sh -c x$X/*.zz ", "bash -oc pipefail ",
          "bash --rcfile f -c ", "bash -c -o $X x ",
          "env sh -c ", "env -i A=1 bash -c ", "env -S ", "exec sh -c ", "exec eval ", "command eval ",
          "builtin eval ", "command -p sh -c ", "sudo -s ", "sudo -u x -i ", "sudo -nu x -s ",
          "sudo -ux -s ", "sudo sh -c ", "sudo -u x env sh -c ", "nohup sh -c ", "time eval ",
          "find -exec sh -c ", "timeout 5 sh -c ", "function f { eval ", "alias x=",
          # run what is in the brackets of "a[$(b)]"
          "let ", "[[ ", "[[ 1 -eq ", "declare ", "builtin declare -i x=", "typeset ", "local ",
          "read ", "mapfile ", "unset ", "[ -v ", "test -v ", "printf -v ", "wait -p ", "trap ",
          # bash reads this word a second time, to see whether it is a number
          "ls >&", "ls >& ", "ls 2>&", "ls 1>& ", "ls {x}>&", "let2>& ", ">& ", ">&log/", "ls >&'x'",
          "{ ls >&", "(ls >& ", "sudo ls >& ", "ls | cat >& ", "if ls >& ", "A=1 ls >& ", "ls >&-",
          "ls >&\t", "x >&2 >&",
          # a pattern can be any command
          "setsid /bin/s[h] -c ", "find -exec /bin/b?sh -c ", "xargs /bin/s[h] -c ",
          "unshare /bin/*sh -c ", "nohup /bin/s[h] -c ", "setsid ~+/s* ", "setsid ~+/x ",
          "find . -name *.c -newer ", "xargs /???/env -S ",
          # programs that run the ones they are given
          "setpriv sh -c ", "setpriv --reuid=1 sh -c ", "choom -n 0 -- sh -c ", "jobs -x sh -c ",
          "catchsegv sh -c ", "/lib64/ld-linux-x86-64.so.2 /bin/sh -c ", "/lib/ld.so /bin/sh -c ",
          "sudo setpriv sh -c ", "ld-2.31.so sh -c ", "systemd-run eval ", "pkexec sh -c ",
          # a script that is a builtin
          "sh read ", "sh /usr/bin/read ", "bash -x read ", "sh -- /usr/bin/unset ", "bash -o posix read ",
          "sh command eval ", "sh command sh -c ", "xargs sh read ", "/usr/bin/read ",
          "[ 1 -eq ", "[ -n x -a 1 -eq ", "test x -o -v ", "[[ -n x && 1 -eq ", "[[ -n x || 1 -eq ",
          "[[ ( 1 -eq ", "[[ -n x ]] && [[ 1 -lt ", "[[ ']] ' = ")),
    (CMD, ('"', 'a "b ', "a ^", '"a" "', "%A% ", '"%A%" ', "%A", "%", "%A%", "copy %A:b=c% ",
           '%A:"=% ', "%ProgramFiles(x86)% ", "for /f %i in ('", "f^or/F ", 'fo"r /f" ', "a & for  /f ",
           # a variable that is not closed yet
           "%A:a= ", "echo %A:a=b c ", "%A:a=\" x\" ", "a %A:",
           # read as a command once more
           "cmd /c ", 'cmd /c "prog" ', "CMD /C ", "cmd/c ", "cmd /s /c ", "cmd /v:on/k ", "cmd /r ",
           "cmd.exe /c ", "c^md /c ", '"cmd" /c ', 'c"m"d /c ', "C:\\Windows\\System32\\cmd.exe /c ",
           '"C:\\a b\\cmd" /c ', "@cmd /c ", "cmd;/c ", "cmd=/c ,", "cmd /c (", "cmd /c (a) ", "a & cmd /c ",
           "(cmd /c ", "@,>x cmd /c ", '^"^"cmd /c ', 'if exist x ^"cmd /c ',
           ">x cmd /c ", "2>x cmd /c ", "cmd >x /c ", "call ", "CALL echo ", "ca^ll ",
           "call:x ", "a|call ", "if a==a call ", "if exist x (call ", "for %i in (a) do call ",
           "for %i in (a) do @cmd /c ", "if a==b (x) else call ", "start ", 'start "" ', "start /b x ",
           "powershell ", "powershell.exe -c ", "pwsh -Command ", "wsl ", "wsl -e sh -c ", "bash ",
           "bash -c ", "sh -c ", "ssh x ", 'sh -c "x "', "sh.exe -lc ", "forfiles /c ",
           # anywhere in a command
           "echo x | cmd /c ", "psexec cmd /c ", "nice cmd.exe /d /s /c ", "timeout 5 cmd/c ",
           "C:/Windows/System32/cmd /c ", "cmd ",
           # what stands there gets the name without its quotes
           "for %i in (", "for /r . %i in (a ", "a & for %i in (a, ", "(for %i in (")))
#: Texts that are no names on Windows but can be words (paths, arguments).
CMD_WORDS = ["a|b", "end\\", "end space\\", ".", "..", "..\\a b", "50%\\x", "%", "%%", "a^%b", "<x>", "*",
             "C:\\Program Files\\x\\", "%CONNAVX:a=b%"]


class OwnHome(support.Tree):
    """The guard of ``connav_support``: no shell of a test has the home folder
    of the user."""

    def test_a_shell_with_the_real_home_does_not_start(self):
        os.mkdir(self.path("home"))
        support.own_home(self, self.path("home"))
        argv = [CMD.program, "/c", "exit"] if WINDOWS else ["/bin/sh", "-c", "exit 0"]
        self.assertEqual(subprocess.run(argv, timeout=20).returncode, 0)
        real = dict(os.environ, HOME=support.REAL_HOME, USERPROFILE=support.REAL_HOME)
        cases = [(real, "real")]
        if not WINDOWS:
            cases += [({k: v for k, v in os.environ.items() if k != "HISTFILE"}, "HISTFILE"),
                      (dict(os.environ, HISTFILE=support.REAL_HOME + "/.bash_history"), "HISTFILE"),
                      (dict(os.environ, HISTFILE=support.REAL_HOME + "/a/b/history"), "HISTFILE")]
        for env, why in cases:
            with self.subTest(why=why):
                self.assertRaisesRegex(support.RealHome, why, subprocess.run, argv, env=env)
                self.assertRaisesRegex(support.RealHome, why, self.terminal, argv, env)
        self.assertRaises(support.RealHome, subprocess.run, "exit", shell=True, env=real)
        for call, args in (
                ("spawnve", (os.P_WAIT, argv[0], argv, real)),
                ("spawnle", (os.P_WAIT, argv[0]) + tuple(argv) + (real,)),
                ("posix_spawn", (argv[0], argv, real)), ("posix_spawnp", (argv[0], argv, real))):
            if hasattr(os, call):
                with self.subTest(call=call):
                    self.assertRaises(support.RealHome, getattr(os, call), *args)
        self.assertEqual(os.spawnv(os.P_WAIT, argv[0], argv), 0)
        self.assertEqual(os.system("exit 0"), 0)
        with mock.patch.dict(os.environ, real):
            self.assertRaises(support.RealHome, os.system, "exit")
            self.assertRaises(support.RealHome, os.spawnl, os.P_WAIT, *argv[:1] + argv)
            self.assertRaisesRegex(support.RealHome, "real", subprocess.run, ["env", "A=1"] + argv)

    @unittest.skipUnless(WINDOWS, "WSL is started from Windows")
    def test_a_shell_of_wsl_does_not_start(self):
        """The guard and ``safe_shell`` are asked; nothing is started here."""
        os.mkdir(self.path("home"))
        support.own_home(self, self.path("home"))
        aliases = "C:\\Users\\x\\AppData\\Local\\Microsoft\\WindowsApps\\"
        for program in (aliases + "bash.EXE", aliases.upper() + "SH.EXE", aliases + "bash.cmd",
                        "C:/Windows/system32/bash.exe", "C:\\WINDOWS\\SysWOW64\\bash",
                        "C:\\Windows\\System32\\wsl.exe", "D:\\x\\WSLHOST.EXE", "wsl", "bash", "sh.exe"):
            with self.subTest(program=program):
                self.assertRaisesRegex(support.RealHome, "WSL", support.own_shell, [program, "-c", "x"])
                with mock.patch.object(shutil, "which", return_value=program):
                    self.assertIsNone(support.safe_shell())
        self.assertRaisesRegex(support.RealHome, "WSL", support.own_shell,
                               ["C:\\x\\env.exe", "A=1", aliases + "bash.exe", "-c", "x"])
        good = "C:\\Program Files\\Git\\usr\\bin\\bash.EXE"
        for program in (good, CMD.program, sys.executable, "C:\\Windows\\System32\\fsutil.exe"):
            with self.subTest(program=program):
                support.own_shell([program, "bash"])
        with mock.patch.object(shutil, "which", return_value=good):
            self.assertEqual(support.safe_shell(), good)

    @staticmethod
    def terminal(argv, env):
        if WINDOWS:
            from console_ui import _conpty
            return _conpty._spawn(argv, 80, 24, None, env)
        from console_ui import ptyproc
        return ptyproc.spawn(argv, 80, 24, env=env)


class ShellCase(ScreenCase):
    """A screen whose shell is asked to end with the test."""

    #: ``$SHELL`` of the run; None: as it is.
    SHELL = None

    def setUp(self):
        super().setUp()
        self.folder("home")
        support.own_home(self, self.path("home"))
        self.environ(CONNAVX="EXPANDED")
        if self.SHELL is not None:
            self.environ(SHELL=self.SHELL)

    def environ(self, **values):
        for name, value in values.items():
            old = os.environ.get(name)
            self.addCleanup(self._put, name, old)
            self._put(name, value)

    @staticmethod
    def _put(name, value):
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    def type(self, s, said, *then):
        """Type ``said``, then the keys ``then``."""
        return s.play(*(tuple(said) + then))

    def rows(self, s):
        frame = s.frames[-1]
        return [frame.row(y).rstrip() for y in range(frame.rows)]

    def see(self, s, line):
        """Wait until a row of the screen is ``line``; no message covers it."""
        del s.app._toasts[:]
        s.until(lambda: line in [row.strip() for row in self.rows(s)])

    def said(self, s, part):
        """``part`` is in a message on the screen."""
        self.assertIsNotNone(s.frames[-1].find(part), "\n".join(self.rows(s)))

    def rest(self, s):
        """Wait until the shell is at its prompt again."""
        s.until(lambda: not s.app.console.busy)

    @property
    def python(self):
        """The interpreter as a word of the shell."""
        return shells.here().word(sys.executable)

    def logger(self):
        """A command that writes its arguments down, one line for a run."""
        script = self.path("log.py")
        if not os.path.exists(script):
            with open(script, "w", encoding="ascii") as f:
                f.write("import json, os, sys\n"
                        "with open(%s, 'a') as f:\n"
                        "    f.write(json.dumps([os.getcwd()] + sys.argv[1:]) + '\\n')\n"
                        % ascii(self.path("log.txt")))
        return "%s %s" % (self.python, shells.here().word(script))

    def logged(self, s, count):
        """The arguments of the first ``count`` runs, once they are there."""
        def lines():
            try:
                with open(self.path("log.txt"), encoding="ascii") as f:
                    return [json.loads(line) for line in f if line.endswith("\n")]
            except OSError:
                return []
        s.until(lambda: len(lines()) >= count)
        return lines()

    def waiting(self):
        """A command that runs until it is told to end."""
        script = self.path("wait.py")
        with open(script, "w", encoding="ascii") as f:
            f.write("print('wait' + 'ing', flush=True)\ninput()\nprint('go' + 'ne', flush=True)\n")
        return "%s %s" % (self.python, shells.here().word(script))

    def run_waiting(self, s, program=True):
        """``program`` False: on POSIX the shell itself waits for a line, and
        that cannot be seen from outside."""
        s.app.command_line.set(self.waiting() if program or WINDOWS else
                               "echo waiting; read x; echo gone")
        s.play("ENTER")
        self.see(s, "waiting")


    def tries(self, s):
        """Try to run a command from the panel. Whatever ConNAV does or asks,
        the end of the script says no; True when it was sent."""
        sent = s.app.console.prompt.command
        seen = []
        with mock.patch.object(s.app.console.prompt, "command",
                               lambda own: seen.append(own) or sent(own)):
            s.play(lambda s: s.app.post(s.app.console.run, "echo NEXT", s.left))
        return bool(seen)

    def asks(self, s, answer):
        """ConNAV cannot tell, and asks before it types; say ``answer``."""
        s.until(lambda: s.app.console.state == "unknown")
        s.play(lambda s: s.app.post(s.app.console.run, "echo NEXT", s.left),
               s.when(lambda: s.app.overlay is not None), s.shot,
               *(("LEFT", "ENTER") if answer else ("ENTER",)))
        self.assertIsNotNone(s.shots[-1].find("The shell is silent"))


# ---------------------------------------------------------------------------
# words, without a shell
# ---------------------------------------------------------------------------

class Words(unittest.TestCase):
    def test_the_reason_comes_before_the_name(self):
        """A message is cut at its end, and a name can be long."""
        for key, said in text.TEXT.items():
            if key.startswith("line.") and "{name}" in said:
                self.assertTrue(said.endswith(": {name}"), key)

    def test_words_for_cmd(self):
        for said, word in (("a.txt", "a.txt"), ("a b", '"a b"'), ("a&b", '"a&b"'), ("-x", ".\\-x"),
                           ("- x", '".\\- x"'), ("2", '"2"'), ("42", '"42"'), ("2a", "2a"),
                           ("--", ".\\--"), ("+", '".\\+"'), ("..", ".."),
                           ("@list", ".\\@list"), ("/x", "\\x"), ("a/b c", '"a\\b c"'),
                           ("a b\\", '"a b\\\\"'), ("50%", '"50"^%""'),
                           ("%A%", '""^%"A"^%""'), ("%", '""^%""'), ("%%", '""^%^%""'),
                           ("%&a", '""^%"&a"'), ("a%b", '"a"^%"b"'), ("a+b", '"a+b"'),
                           ("C:\\x", "C:\\x"), ("a^b", '"a^b"')):
            with self.subTest(said=said):
                self.assertEqual(CMD.word(said), word)
        for said in ("", 'a"b', "a\nb", "a\rb", "\x1b", "\x7f", "\x9b", "\udc80", "\ud800x",
                     "a\0", "\u2028"):
            with self.subTest(refused=said):
                self.assertRaises(shells.NoWord, CMD.word, said)
        for why, names in (
                ("line.odd_name", ("f.", "f ", " ", "...", "C:\\b\\dir.", "C:\\b\\dir \\x", "x..\\y",
                                   "con", "NUL.txt", "a\\Aux\\b", "com1", "LPT\u00b2", "nul .x", "C:/b./x")),
                ("line.bang", ("!x!", "a!b", "C:\\x!\\y"))):
            for said in names:
                with self.subTest(refused=said):
                    with self.assertRaises(shells.NoWord) as e:
                        CMD.word(said)
                    self.assertEqual(e.exception.why, why)

    def test_a_name_in_the_middle_of_a_word(self):
        for shell, before, name, line in (
                (CMD, "p out\\", "a b", 'p "out\\a b"'), (CMD, "p .\\", "a b", 'p ".\\a b"'),
                (CMD, "p out\\", "a", "p out\\a"), (CMD, 'p "o t\\"', "a", 'p "o t\\a"'),
                (CMD, 'p ""', "-x", "p .\\-x"), (CMD, "p x", "-y", "p x-y"),
                (CMD, "p o^&t\\", "a", 'p "o&t\\a"'), (CMD, "p a,b\\", "a b", 'p a,"b\\a b"'),
                (CMD, "p x", "50% y", 'p "x50"^%" y"'), (CMD, "p ", "a b", 'p "a b"'),
                (CMD, "p out\\", "a b\\", 'p "out\\a b\\\\"'),
                (CMD, "copy one.txt+", "a b", 'copy one.txt+"a b"'), (CMD, "copy a+b+", "c", "copy a+b+c"),
                (CMD, 'copy "a b"+', "-x", 'copy "a b"+.\\-x'), (CMD, "copy a+b\\", "c d", 'copy "a+b\\c d"'),
                (CMD, "copy a,", "b c", 'copy a,"b c"'), (CMD, "copy a;", "b c", 'copy a;"b c"'),
                (CMD, "p --x=", "b c", 'p --x="b c"'),                 (SH, "p out/", "a b", "p out/'a b'"), (SH, "p x", "-y", "p x-y"),
                (SH, "p 'o t'/", "-y", "p 'o t'/-y"), (SH, "p ''", "-y", "p ''./-y"),
                (SH, "p $X/", "-y", "p $X/./-y"), (SH, "p ", "-y", "p ./-y")):
            with self.subTest(before=before, name=name):
                self.assertEqual("".join(shell.put(before, name)), line)
                self.assertTrue(shell.whole(before))
                start, word = shell.put(before, name)
                self.assertTrue(shell.reads([start, ""], [word]))
        for before, name in (("p con", ".x"), ("p a^\"", "b"), ("p a!", "b")):
            with self.subTest(refused=before):
                self.assertRaises(shells.NoWord, CMD.put, before, name)
        # what the program would take for something else
        for before, after in (("p out\\", ""), ('p "C:\\d\\" ', ""), ('p ^" ', ' ^"')):
            with self.subTest(before=before):
                self.assertFalse(CMD.reads([before, after], ['"a b"']))
        self.assertTrue(CMD.reads(['p "C:\\d\\\\" ', ""], ['"a b"']))
        # two quotes inside of quotes end them for some programs
        self.assertFalse(CMD.reads(['p "a"" " ', ""], ['"a b"']))

    def test_words_for_sh(self):
        for said, word in (("a.txt", "a.txt"), ("a b", "'a b'"), ("it's", "'it'\\''s'"),
                           ("-x", "./-x"), ("--", "./--"), ("+", "./+"), ("2", "'2'"), ("+!x", "'./+!x'"),
                           ("@list", "./@list"), ("/-x", "/-x"), ("+\t", "\"$(printf './+\\011')\""),
                           ("a\nb", "\"$(printf 'a\\012b')\""), ("~", "'~'"),
                           ("\udcff", "\"$(printf '\\377')\""), (" ", "' '"), ("\\", "'\\'"),
                           ("\t%", "\"$(printf '\\011\\045')\"")):
            with self.subTest(said=said):
                self.assertEqual(SH.word(said), word)
        for said in ("", "a\0b", "a\n", "\ud800", "\n"):
            with self.subTest(refused=said):
                self.assertRaises(shells.NoWord, SH.word, said)

    def test_no_word_has_a_control_character(self):
        for shell in (CMD, SH):
            for name in NAMES + POSIX_NAMES + CMD_WORDS:
                try:
                    word = shell.word(name)
                except shells.NoWord:
                    continue
                with self.subTest(name=name):
                    self.assertTrue(shell.sendable(word), word)

    def test_a_word_reads_back(self):
        for shell in (CMD, SH):
            for name in NAMES + CMD_WORDS:
                word = shell.word(name)
                if "printf" in word or "\\\\\"" in word:
                    continue
                want = name if name[0] not in "-+@" and (shell is CMD or "=" not in name) else \
                    (".\\" if shell is CMD else "./") + name
                with self.subTest(shell=type(shell).__name__, name=name):
                    self.assertEqual(shell.literal(word), want)
                    self.assertEqual(shell.tail("copy " + word), (5, want))
                    self.assertTrue(shell.reads(["copy ", " x"], [word]))

    def test_where_a_word_may_stand(self):
        for table, fit in ((FIT, True), (UNFIT, False)):
            for shell, texts in table:
                for before in texts:
                    with self.subTest(before=before, fit=fit):
                        self.assertEqual(shell.whole(before), fit)

    def test_nothing_is_known_after_what_is_not_read(self):
        for before in ('"$(basename "', "$(", "`x` ", "${x} ", "$((1)) ", "<<E ", '$"a" ', "$'a' ",
                       "(( ", '"${x:-"', "echo !! ", "# "):
            for said in ("a", "'a b'"):
                with self.subTest(before=before, said=said):
                    self.assertIsNone(SH.tail(before + said))
                    self.assertIsNone(SH.literal(before + said))
                    self.assertIsNone(SH.cd_of("cd " + before + said))
        self.assertIsNone(CMD.tail("echo %A,x"))            # what follows may end the name
        for before in ("%A% ", "%A:x=y z%", "for /f ", 'copy "%A%" '):
            with self.subTest(before=before):
                self.assertIsNone(CMD.tail(before + "a"))
                self.assertIsNone(CMD.literal(before + "a"))
                self.assertIsNone(CMD.cd_of("cd " + before + "a"))
        self.assertEqual(SH.tail("echo 'a b' \"x y"), (11, "x y"))
        self.assertEqual(CMD.tail('echo 100% "x y'), (10, "x y"))
        self.assertEqual(SH.literal("'$(x)'"), "$(x)")

    def test_a_command_is_tied_to_its_cd(self):
        for command, line in (
                ("dir", "dir"), ("a && b", "a && b"), ("a | b", "a | b"), ("a & b", "(a & b)"),
                ("a || b", "(a || b)"), ("echo (x)", "echo (x)"), ('echo "a & )"', 'echo "a & )"'),
                ("(a & b)", "((a & b))"), ("a & (b)", "(a & (b))"), ("echo :)", "echo :)"),
                ("for %i in (1 2) do @a & b", "(for %i in (1 2) do @a & b)"),
                ("for %i in (1 2) do (a & b)", "(for %i in (1 2) do (a & b))"),
                ("for %i in (1 2) do a", "(for %i in (1 2) do a)"), ("echo %A%", "echo %A%"),
                ("if a==b c", "(if a==b c)"), ("echo a ^& b", "echo a ^& b"), ("x %A% for", None),
                # what follows would be a part of these, or their brackets are not known
                ("rem a", None), ("for %i do (a)", None), ("%A% b", None), ('"%A%" b', None),
                ("if a==b echo :)", None), ("(if %A%==b c)", None), ("a ^", None), ('a "b', None),
                ("@rem a", None), ("if/i a==b echo :(", None)):
            with self.subTest(command=command):
                self.assertEqual(
                    CMD.cd("C:\\x", command, "tok.7"),
                    ("cd /d C:\\x && %s& title tok.7" % line, "tok.7") if line else
                    ("cd /d C:\\x && " + command, None))
                self.assertNotIn("title", CMD.cd("C:\\x", command)[0])
        for command in ("a) & b", "echo (a & b) & c", "echo do (a & b)", "echo in (a & b)",
                        "if x (a & b)", "(a & b", "a & b)", "(a) & )b(", 'a & echo "b', "a & b ^",
                        "for %i do (a & b)", '"&" ( & )', "a) & (b", "a & rem b"):
            with self.subTest(command=command):
                self.assertRaises(shells.NoGroup, CMD.cd, "C:\\x", command)
        for command, line in (
                ("ls", "cd /x && ls"), ("a && b", "cd /x && a && b"), ("a | b", "cd /x && a | b"),
                ("a; b", "cd /x && eval 'a; b'"), ("a || b", "cd /x && eval 'a || b'"),
                ("a &", "cd /x && eval 'a &'"), ("@a; b", "cd /x && eval '@a; b'")):
            with self.subTest(command=command):
                self.assertEqual(SH.cd("/x", command, "tok.7"), (line, None))

    def test_devices_and_switches(self):
        for name in ("clock$", "CLOCK$.txt", "a\\conin$", "conout$ .x"):
            self.assertRaises(shells.NoWord, CMD.word, name)
        self.assertEqual(CMD.word("clock"), "clock")
        for before in ("cmd /r ", "cmd.exe/r", "x | cmd /q /r ", "psexec cmd /r ", "nice cmd.exe /q/r "):
            self.assertFalse(CMD.whole(before), before)

    def test_a_line_with_a_loop(self):
        for line, loops in (
                ("dir", False), ("", False), ("for %i in (a) do b", True), ("FOR /L %i in (1,1,2) do b", True),
                ("for/l %i in (1,1,2) do b", True), ("@for %i in (a) do b", True), ("a & for %i in (a) do b", True),
                ("(for %i in (a) do b)", True), ("f^or %i in (a) do b", True), ("if a==b for %i in (a) do b", True),
                ("if a==b (x) else for %i in (a) do b", True), ("if a==b @for %i in (a) do b", True),
                ("echo for you", False), ("dir for", False), ("format x", False), ("echo %A%", False),
                ("%A% b", True), ("a & %A%", True)):
            with self.subTest(line=line):
                self.assertEqual(CMD.loops(line), loops)

    def test_a_line_is_measured_as_it_is_read(self):
        wide, wider = "\u65e5", "\U0001f600"
        for shell, char, most in ((SH, "x", SH.limit), (SH, wide, SH.limit // 3),
                                  (SH, wider, SH.limit // 4), (CMD, "x", 8000),
                                  (CMD, wide, 8000), (CMD, wider, 4000)):
            # what is sent around the line takes its part of the room
            room = most - 1
            fits = next(n for n in range(room + 40, 0, -1) if shell.sendable(char * n))
            with self.subTest(shell=type(shell).__name__, char=ascii(char)):
                self.assertLess(abs(fits - room), 40)
                self.assertFalse(shell.sendable(char * (fits + 1)))
                self.assertLess(fits, shell.limit)
        self.assertLessEqual(SH.limit, 4096 if sys.platform.startswith("linux") else 1024)
        for shell in (SH, CMD):
            for line in ("a\udcff", "a\ud800", "a\nb", "a\x1b", "", "  "):
                self.assertFalse(shell.sendable(line), ascii(line))

    def test_commands_one_after_the_other(self):
        self.assertEqual(CMD.join(["a ", "b"]), "a & b")
        self.assertEqual(SH.join(["a", " b"]), "a; b")
        self.assertEqual(SH.join(["a &", "b"]), "a & b")
        # an open quote or a comment of one does not reach the next one
        for one in ('a "', "a '", "a # b", 'a "$(x', "a `x", "a \\"):
            with self.subTest(one=one):
                got = SH.join([one, "b 'c d'"])
                self.assertEqual(got, "eval %s; b 'c d'" % SH._quoted(one))
                self.assertEqual(SH.join([one]), one)
        for one in ('a "', "a ^", "a %X%", "for /f x"):
            with self.subTest(one=one):
                self.assertRaises(shells.NoGroup, CMD.join, [one, "b"])
                self.assertEqual(CMD.join([one]), one)

    def test_where_a_cd_goes(self):
        home = os.path.expanduser("~")
        for said, goes in (
                ("cd ..", ".."), ("cd..", ".."), ("cd\\", "\\"), ("CD /D d:\\x y", "d:\\x y"),
                ('cd "a b"', "a b"), ("chdir a", "a"), ("d:", "d:\\"), ("cd d:", "d:\\"),
                ("cd ~", ""), ("cd ~\\x", home + "\\x"), ("cd -", "-"),
                ("cd", None), ("cd a & b", None), ("cd %TEMP%", None), ("cd /?", None),
                ("cdx", None), ("cd a > b", None), ('cd "a', None), ("echo cd", None)):
            with self.subTest(cmd=said):
                self.assertEqual(CMD.cd_of(said), goes)
        for said, goes in (
                ("cd ..", ".."), ("cd", ""), ("cd ~", ""), ("cd ~/x", os.path.join(home, "x")),
                ("cd 'a b'", "a b"), ("cd a\\ b", "a b"), ("cd -- -x", "-x"), ("cd -", "-"),
                ("cd a b", None), ("cd a; b", None), ("cd $HOME", None), ("cd a*", None),
                ("cd `x`", None), ("cd 'a", None), ("cd..", None), ("cd ~me", None),
                ("cd {a,b}", None), ("cd a && b", None),
                # the rest after "~/" is no full path, and is one word
                ("cd ~//x", os.path.join(home, "x")), ("cd ~///", ""), ("cd ~/", ""),
                ("cd ~/'/x'", os.path.join(home, "x")),
                ("cd ~/ x", None), ("cd ~// x", None), ("cd ~/\\ x", os.path.join(home, " x"))):
            with self.subTest(sh=said):
                self.assertEqual(SH.cd_of(said), goes)

    def test_the_shell_of_the_system(self):
        if WINDOWS:
            root = os.environ["SystemRoot"]
            own = os.path.join(root, "System32", "cmd.exe")
            for comspec, program in (("C:\\x\\cmd.exe", "C:\\x\\cmd.exe"), ("C:\\x\\other.exe", own),
                                     ("cmd.exe", own), ("", own)):
                with self.subTest(comspec=comspec):
                    got = shells.here({"COMSPEC": comspec, "SystemRoot": root})
                    self.assertEqual(got.argv(), [program, "/e:on", "/v:off"])
        else:
            for given, program in (("/usr/bin/bash", "/usr/bin/bash"), ("/usr/bin/fish", "/bin/sh"),
                                   ("bash", "/bin/sh"), ("", "/bin/sh"), ("/bin/zsh", "/bin/sh"),
                                   ("/bin/dash", "/bin/sh")):
                with self.subTest(given=given):
                    shell = shells.here({"SHELL": given})
                    self.assertEqual(shell.argv(), [program])
                    bash = program.endswith("bash")
                    self.assertEqual(shell.argv("/f"), [program] + ["--rcfile", "/f"] * bash)
                    env = shell.env("tok", {"ENV": "mine"}, "/f")
                    self.assertEqual(env, {} if bash else {
                        "ENV": "$CONNAV_START", "CONNAV_START": "/f", "CONNAV_ENV": "mine"})

    def test_a_program_is_not_looked_for_in_the_current_folder(self):
        env = CMD.env("tok", {"PROMPT": "mine$G"})
        self.assertEqual(env["NoDefaultCurrentDirectoryInExePath"], "1")
        self.assertTrue(env["PROMPT"].endswith("mine$G$e]133;B;tok;$p$e\\"))
        here = [os.path.abspath(p) for p in ("x", "y z")]
        for shell in (CMD, SH) if WINDOWS else (SH,):
            path = os.pathsep.join(["", here[0], ".", "rel", here[1], ""])
            self.assertEqual(shell.env("tok", {"PATH": path})["PATH"], os.pathsep.join(here))
            self.assertNotIn("PATH", shell.env("tok", {"PATH": here[0]}))

    def test_a_path_with_quotes(self):
        for path, kept in (('"C:\\a;b";x;C:\\c', '"C:\\a;b";C:\\c'), ('C:\\a;"C:\\b;C:\\c', "C:\\a"),
                           ('"C:\\a";."";C:\\"b;c"\\d;', '"C:\\a";C:\\"b;c"\\d')):
            with self.subTest(path=path), \
                    mock.patch.object(shells.os, "pathsep", ";"), \
                    mock.patch.object(shells.os.path, "isabs", lambda p: p[1:3] == ":\\"):
                self.assertEqual(CMD.env("tok", {"PATH": path})["PATH"], kept)

    def test_no_text_is_too_much(self):
        """Whatever stands in the command line: the functions that read it
        answer, or refuse with one of their two exceptions."""
        import random
        dice = random.Random(17)
        bits = ["$(cat ", "`", "((", "$((", "!x", "#", "ls;$(cat ", "ls|$(", "echo x >&$(", "'", '"', "\\",
                "^", "%", "%x%", " ", "\t", "a", "b.txt", "=", "A=", "[[", "]]", "[", "{", "}", "&", "&&",
                "|", "||", ";", "<", ">", ">&", "2>", "&>", "(", ")", "$", "${", "$x", "~", "cd", "cd ",
                "cd /d ", "eval ", "env -S", "for", "if", "do", "\u65e5", "\0", "\n", "\r", "\udcff", "-c", "--",
                "/", "C:", "*", "?", "C:\\", ",", "@", "sh -c ", "cmd /c "]
        texts = [""] + bits + ["".join(dice.choice(bits) for _ in range(dice.randint(2, 7)))
                               for _ in range(2500)]
        names = ["x", "a b", "-x", "a=b", "%x%", "it's", '"', "", "\n", "\0", "x.", "nul", "\ud800", "!", "7"]
        for shell in (SH, CMD, shells.PosixShell("/bin/bash")):
            for i, said in enumerate(texts):
                name, after = names[i % len(names)], texts[(i * 7) % len(texts)]
                calls = [(shell.put, said, name), (shell.word, said), (shell.whole, said),
                         (shell.tail, said), (shell.cd_of, said), (shell.literal, said),
                         (shell.open_rest, said, after), (shell.takes, said, "", name, after, " "),
                         (shell.takes, said, name, "x", after), (shell.reads, [said, after], [name]),
                         (shell.join, [said, after]), (shell.cd, "C:\\a", said, "tok.1"),
                         (shell.sendable, said)]
                if shell is CMD:
                    calls.append((shell.loops, said))
                for fn, *args in calls:
                    try:
                        fn(*args)
                    except (shells.NoWord, shells.NoGroup):
                        pass
                    except Exception as e:
                        self.fail("%s%s: %r" % (fn.__qualname__, ascii(tuple(args)), e))

    def test_the_word_of_the_mark_is_in_no_environment_of_sh(self):
        for shell in (SH, shells.PosixShell("/bin/bash")):
            self.assertNotIn("tok1", str(shell.env("tok1", {"PATH": "x", "ENV": "y"}, "/f")))
            self.assertEqual(shell.start_file("tok1").count("tok1"), 1)
        self.assertIsNone(CMD.start_file("tok1"))


class Mark(unittest.TestCase):
    """``_console.Prompt``: what the output of a shell tells."""

    A, B = "\x1b]133;A;tok\x1b\\", "\x1b]133;B;tok\x07"
    TITLE = "\x1b]0;tok.1\x07"
    NEXT = "\r\n>" + B                  # cmd has read a line, and is there again

    def setUp(self):
        self.now = 100.0
        patch = mock.patch.object(_prompt.time, "monotonic", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)

    def prompt(self, *pieces, cmd=CMD):
        self.vt = Vt(80, 24)
        self.got = []
        prompt = _prompt.Prompt("tok", cmd, self.vt)
        self.feed(prompt, *pieces)
        return prompt

    def feed(self, prompt, *pieces):
        for piece in pieces:
            prompt.feed(piece, lambda data: self.got.append(data) or self.vt.feed(data))

    def after(self, prompt, seconds=5.0, editing=lambda: False):
        """What is known when nothing came for ``seconds``: two looks."""
        prompt.look(editing)
        self.now += seconds
        return prompt.look(editing)

    def idle(self, cmd=CMD):
        prompt = self.prompt(self.B if cmd else self.A, cmd=cmd)
        self.assertEqual(self.after(prompt), "idle")
        return prompt

    def test_only_the_mark_of_this_shell_counts(self):
        for said in ("", "C:\\>", "\x1b]133;A\x1b\\", "\x1b]133;B;other\x1b\\", "\x1b]133;B;tokx\x07",
                     "\x1b]133;C;tok\x07", "]133;B;tok", "\x1b]7;tok\x07"):
            with self.subTest(said=said):
                self.assertIsNone(self.after(self.prompt(said)))
        self.assertEqual(self.after(self.prompt(self.A)), "idle")
        self.assertEqual(self.after(self.prompt((">" + self.B).encode("ascii"))), "idle")

    def test_the_folder_comes_with_the_mark(self):
        """In the mark itself: what else reports a folder, before it, behind
        it or with a mark without the word, is not the shell."""
        end = "\x1b\\"
        forged = "\x1b]7;/forged" + end + "\x1b]133;A;/forged" + end + "\x1b]133;A;other;/forged" + end
        for cmd, kind in ((None, "A"), (CMD, "B")):
            def at(folder):
                return "\x1b]7;%s%s\x1b]133;A%s>\x1b]133;%s;tok;%s%s" % (folder, end, end, kind,
                                                                        folder, end)
            bare = "\x1b]133;%s;tok%s" % (kind, end)
            for said, place in ((at("/a"), "/a"), (forged + at("/a"), "/a"), (forged + bare, None),
                                (at("/a") + forged, "/a"), (at("/a") + at("/b;c"), "/b;c"),
                                (at("/a") + forged + "x" * 9000 + at("/b"), "/b"),
                                (at("/" + "d" * 4000), "/" + "d" * 4000),
                                (at("/a") + at(""), None), (bare, None),
                                (at("/\u00e4\u65e5"), "/\u00e4\u65e5"), (at("/\udcff"), "/\udcff")):
                data = said.encode("utf-8", "surrogateescape")
                for cut in (None, 1, len(data) // 2, len(data) - 1):
                    with self.subTest(cmd=cmd, said=ascii(said[:60]), cut=cut):
                        pieces = [data] if cut is None else [data[:cut], data[cut:]]
                        self.assertEqual(self.prompt(*pieces, cmd=cmd).said, place)
        # much output before a mark that comes in two pieces
        said = "x" * 8190 + "\x1b]133;A;tok;/" + "d" * 4090 + end
        for cut in range(len(said) - 4120, len(said), 57):
            self.assertEqual(self.prompt(said[:cut], said[cut:], cmd=None).said, "/" + "d" * 4090)

    def test_the_folder_while_a_line_runs(self):
        """The one the shell was in when it got the line."""
        def at(folder, kind):
            return "\x1b]133;%s;tok;%s\x1b\\" % (kind, folder)
        prompt = self.prompt(at("/a", "A"), cmd=None)
        self.assertEqual((self.after(prompt), prompt.place()), ("idle", "/a"))
        prompt.line()
        prompt.line()                   # a program may have taken this one
        self.feed(prompt, at("/b", "A"))
        self.assertEqual((self.after(prompt), prompt.place()), (None, "/a"))
        self.feed(prompt, at("/c", "A"))
        self.assertEqual((self.after(prompt), prompt.place()), ("idle", "/c"))
        # cmd writes its prompt before each command of a "for", too
        prompt = self.prompt(at("/a", "B"))
        self.assertEqual((self.after(prompt), prompt.place()), ("idle", "/a"))
        prompt.command("tok.1")
        self.feed(prompt, "\r\n" + at("/b", "B"))
        self.assertNotEqual(self.after(prompt, 0), "idle")
        self.assertEqual(prompt.place(), "/a")
        self.feed(prompt, self.TITLE + "\r\n" + at("/c", "B"))
        self.assertEqual((self.after(prompt), prompt.place()), ("idle", "/c"))

    def test_a_mark_while_the_shell_is_not_alone(self):
        """Any program can write one then. It changes neither the state nor
        the folder, however long it is ago, whatever was typed meanwhile."""
        def mark(folder):
            return "\r\n>\x1b]133;B;tok;%s\x07" % folder
        alone, self.vt, self.got = [True], Vt(80, 24), []
        prompt = _prompt.Prompt("tok", CMD, self.vt, lambda: alone[0])
        self.feed(prompt, mark("/a"))
        self.assertEqual((self.after(prompt), prompt.place()), ("idle", "/a"))
        prompt.key("x")
        prompt.line()
        alone[0] = False
        for forged in ("/b", "/c"):
            self.feed(prompt, "x", mark(forged))
            self.assertEqual((self.after(prompt), self.after(prompt, 1000.0)), (None, None))
            self.assertEqual((prompt.said, prompt.place(), prompt.waits()), (forged, "/a", False))
            prompt.key("y")
            prompt.line()                       # an Enter for the program
            self.assertEqual((self.after(prompt), prompt.place()), (None, "/a"))
        # that of the shell, when the program has ended: one mark too many
        prompt = _prompt.Prompt("tok", CMD, self.vt, lambda: alone[0])
        alone[0] = True
        self.feed(prompt, mark("/a"))
        self.assertEqual(self.after(prompt), "idle")
        prompt.key("x")
        prompt.line()
        alone[0] = False
        self.feed(prompt, "x", mark("/b"))
        self.assertIsNone(self.after(prompt))
        alone[0] = True
        self.feed(prompt, mark("/a"))
        self.assertEqual((self.after(prompt), prompt.place()), (None, "/a"))

    def test_a_mark_in_pieces(self):
        for cut in range(1, len(self.B)):
            with self.subTest(cut=cut):
                said = "x" + self.B + "\x1b[K"
                self.assertEqual(self.after(self.prompt(said[:cut + 1], said[cut + 1:])), "idle")
                self.assertEqual(b"".join(self.got), said.encode("ascii"))

    def test_foreign_marks_do_not_push_it_out(self):
        prompt = self.idle()
        prompt.line()
        self.feed(prompt, *["\x1b]133;B;other\x07x"] * 5000)
        self.assertIsNone(self.after(prompt))
        self.feed(prompt, self.B)
        self.assertEqual(self.after(prompt), "idle")

    def test_what_comes_after_it(self):
        for after, waits in (("", True), ("\x1b[K\x1b[?25h\x1b]0;title\x07\r", True), ("prog", False),
                             ("\x1b[2Cx", False), ("\n", False), ("\x1b[2", True), ("\x1b]0;ti", True),
                             ("x" * 5000, False), ("x" * 5000 + "\x1b[2K" * 60, False)):
            with self.subTest(after=after[:20]):
                self.assertEqual(self.after(self.prompt(self.B, after)), "idle" if waits else None)
                self.assertEqual(self.after(self.prompt(self.A, after, cmd=None)), "idle")

    def test_time_counts_between_two_looks_at_the_same_output(self):
        prompt = self.idle()
        prompt.line()
        self.feed(prompt, self.B)
        self.now += 60                          # ConNAV was held up
        self.assertEqual(prompt.look(), "soon")
        self.now += _prompt.SLOW - 0.1
        self.assertEqual(prompt.look(), "soon")
        self.feed(prompt, "\x1b[K")
        self.now += 60
        self.assertEqual(prompt.look(), "soon")
        self.now += _prompt.SLOW
        self.assertEqual(prompt.look(), "idle")
        self.feed(prompt, "prog")               # it was a ``for`` after all
        self.assertIsNone(self.after(prompt))

    def test_every_line_needs_a_mark_of_its_own(self):
        for cmd, mark in ((CMD, self.NEXT), (None, self.A)):
            for lines in (1, 2, 3):
                prompt = self.idle(cmd)
                for _n in range(lines):
                    prompt.line()
                for _n in range(lines):
                    with self.subTest(cmd=cmd is not None, lines=lines):
                        self.assertIsNone(self.after(prompt))
                        self.feed(prompt, mark)
                self.assertEqual(self.after(prompt), "idle")
            # a program took one of them: that does not end by itself
            prompt.line()
            prompt.line()
            self.feed(prompt, mark)
            self.assertIsNone(self.after(prompt, 60))
            prompt.line()
            self.feed(prompt, mark)
            self.assertIsNone(self.after(prompt, 60))
            prompt.trust()
            self.assertEqual(prompt.look(), "idle")
            prompt.command("tok.1" if cmd else None)
            self.assertIsNone(self.after(prompt))
            self.feed(prompt, *[self.TITLE, mark] if cmd else [mark])
            self.assertEqual(prompt.look(), "idle")

    def test_lines_before_the_first_prompt(self):
        for cmd, mark in ((CMD, self.NEXT), (None, self.A)):
            prompt = self.prompt(cmd=cmd)
            prompt.line()
            self.feed(prompt, mark)
            self.assertIsNone(self.after(prompt))
            self.feed(prompt, mark)
            self.assertEqual(self.after(prompt), "idle")

    def test_an_interrupt(self):
        for cmd, mark in ((CMD, self.NEXT), (None, self.A)):
            with self.subTest(cmd=cmd is not None):
                prompt = self.idle(cmd)
                prompt.interrupt()              # at the prompt it brings a new one
                self.assertIsNone(self.after(prompt))
                self.feed(prompt, mark)
                self.assertEqual(prompt.look(), "idle")
                prompt.line()
                prompt.interrupt()              # to a program: the mark of the line comes
                self.feed(prompt, mark)
                self.assertEqual(self.after(prompt), "idle")
                # the lines behind one that went to a program: were they read?
                prompt.line()
                prompt.interrupt()
                prompt.line()
                self.feed(prompt, mark, mark)
                self.assertIsNone(self.after(prompt))

    def test_the_end_of_a_line_of_connav(self):
        prompt = self.idle()
        prompt.command("tok.1")
        for _n in range(3):                     # a ``for``: prompts, and the commands behind
            self.feed(prompt, self.B)
            self.assertIsNone(self.after(prompt, 60))
            self.feed(prompt, "for x\r\nout\r\n")
        self.feed(prompt, "\x1b]0;tok.11\x07", "\x1b]0;tok.1 - x\x07", "\x1b]0;tokx1\x07", self.B)
        self.assertIsNone(self.after(prompt))
        self.feed(prompt, self.TITLE)
        self.assertIsNone(self.after(prompt))
        self.feed(prompt, "\r\n>" + self.B)
        self.assertEqual(prompt.look(), "idle")
        # what a program in the background writes does not change that
        self.feed(prompt, "more\r\n", self.TITLE)
        self.assertEqual(prompt.look(), "idle")
        prompt.command("tok.2")
        self.feed(prompt, self.TITLE, self.B)
        self.assertIsNone(self.after(prompt))
        self.feed(prompt, self.TITLE.replace("1", "2") + ">" + self.B)
        self.assertEqual(prompt.look(), "idle")
        prompt.command(None)                    # a line that cannot say it
        self.feed(prompt, self.B)
        self.assertIsNone(self.after(prompt))

    def test_an_enter_for_the_program_of_connavs_line(self):
        for cmd, mark in ((CMD, self.TITLE + ">" + self.B), (None, self.A)):
            with self.subTest(cmd=cmd is not None):
                yes = lambda: True                                      # noqa: E731
                prompt = self.idle(cmd)
                prompt.command("tok.1" if cmd else None)
                prompt.line()
                prompt.line()
                self.feed(prompt, "out\r\n" + mark)
                self.assertEqual(prompt.look(yes), "soon")
                self.assertEqual(self.after(prompt, _prompt.QUIET, yes), "idle")
                if cmd:
                    # one that was left is read by cmd, and stands behind the prompt
                    self.feed(prompt, "set /p x=")
                else:
                    self.assertIsNone(self.after(prompt, 60))           # ``read``
                    self.feed(prompt, "read -n1 x\r\n")
                self.assertIsNone(self.after(prompt, 60, yes))
                self.feed(prompt, *[self.NEXT if cmd else self.A] * 2)
                self.assertEqual(self.after(prompt), "idle")

    def test_the_lines_cmd_reads(self):
        for line, known in (("dir", True), ("for %i in (1) do x", False), ("di\x1b[Dfor \x1b[2G", True),
                            ("xx\b\bfor %i in (1) do x", False), ("%A%", False)):
            for cut in (0, 1, len(line)):
                with self.subTest(line=line, cut=cut):
                    prompt = self.idle()
                    prompt.line()
                    self.feed(prompt, line[:cut], line[cut:], "\r\n", "out\r\n", ">" + self.B)
                    self.assertEqual(self.after(prompt), "idle" if known else None)
        # more prompts than lines: a batch file that shows its commands
        prompt = self.idle()
        prompt.line()
        self.feed(prompt, "x.bat\r\n>" + self.B, "a\r\n>" + self.B)
        self.assertIsNone(self.after(prompt))
        prompt.line()                           # one more line does not make them even
        self.assertIsNone(self.after(prompt))
        # a line over more rows, and one that is not on the screen any more
        for more, known in (("", True), ("\n" * 40, True)):
            prompt = self.idle()
            prompt.line()
            self.feed(prompt, "echo " + "x" * 100 + " for\r\n" + more + ">" + self.B)
            self.assertEqual(self.after(prompt), "idle" if known else None)
        prompt = self.idle()
        prompt.key(None)                        # from the history of cmd
        prompt.line()
        self.vt.resize(40, 24)
        self.feed(prompt, "dir\r\n>" + self.B)
        self.assertIsNone(self.after(prompt))

    @staticmethod
    def again(lines, cols, rows, at):
        """What Windows writes when the terminal got another size: ``lines``,
        and blank ones up to its height; the cursor goes to ``at``."""
        high = sum(max(1, -(-len(line) // cols)) for line in lines)
        return "\x1b[?25l\x1b[8;%d;%dt\x1b[H%s\x1b[K%s\x1b[?25h" % (
            rows, cols, "\x1b[K\r\n".join(lines + [""] * (rows - high)),
            "" if at is None else "\x1b[%d;%dH" % at)

    def sized(self, prompt, cols, rows, screen=None):
        """The terminal gets another size, and Windows writes ``screen`` (the
        arguments of ``again`` around the size), or what is on it now."""
        prompt.resized(cols, rows)
        self.vt.resize(cols, rows)
        if screen is None:
            x, y = self.vt.cursor()[:2]
            screen = [line.rstrip() for line in self.vt.text()][:y + 1], (y + 1, x + 1)
        self.feed(prompt, self.again(screen[0], cols, rows, screen[1]))

    #: The screen behind the prompt of ``began`` below, at any size.
    OLD = ["old", "C:\\>"], (2, 5)

    def test_a_screen_that_is_written_again(self):
        """After another size, right after the start: no program wrote that.
        Under load it comes behind the first prompt before that is known to
        wait."""
        def began(resized, *size):
            prompt = self.prompt("old\r\n")
            if resized == "before":
                prompt.resized(*size)
            self.feed(prompt, "\x1b]133;A\x1b\\C:\\>" + self.B)
            self.assertEqual(prompt.look(), "soon")
            if resized == "behind":
                prompt.resized(*size)
            return prompt
        again = self.again(self.OLD[0], 80, 24, self.OLD[1])
        for resized, size, known in (("before", (80, 24), "idle"), ("behind", (80, 24), "idle"),
                                     (None, (), None), ("behind", (80, 23), None), ("before", (80, 25), None)):
            for cut in (0, 1, 20, 40, len(again) - 8):
                with self.subTest(resized=resized, size=size, cut=cut):
                    prompt = began(resized, *size)
                    self.feed(prompt, again[:cut])
                    prompt.look()
                    self.feed(prompt, again[cut:])
                    self.assertEqual(self.after(prompt), known)
        # another size while the screen of the one before is being written
        prompt = began("behind", 80, 24)
        self.feed(prompt, again[:40])
        prompt.resized(80, 24)
        self.feed(prompt, again[40:] + again)
        self.assertEqual(self.after(prompt), "idle")
        # one screen is written for a size, and one for two that follow at once
        prompt = began("behind", 80, 24)
        self.feed(prompt, again + again)
        self.assertIsNone(self.after(prompt))
        prompt = began("behind", 70, 9)
        prompt.resized(80, 24)
        self.feed(prompt, again)
        self.assertEqual(self.after(prompt), "idle")
        # the cursor is placed only where it is not already
        prompt = began("behind", 80, 2)
        self.feed(prompt, self.again(self.OLD[0], 80, 2, None))
        self.assertEqual(self.after(prompt), "idle")
        # a program that writes something then is one, behind the screen or in it
        for said in ("x", "\r\nx", "\r\n", "\x1b[5;1Hx\x1b[2;5H", "\x1b[2;1HD\x1b[2;5H", "\x1b[2;4H"):
            with self.subTest(said=said):
                prompt = began("behind", 80, 24)
                self.feed(prompt, again, said)
                self.assertIsNone(self.after(prompt))
        for lines, at in ((["old", "C:\\>x"], (2, 6)), (["old", "C:\\>", "x"], (2, 5)), (["C:\\>", "C:\\>"], (2, 5)),
                          (["old", "C:\\>", "", "C:\\>"], (4, 5)), (["", ""], (2, 1))):
            with self.subTest(lines=lines):
                prompt = began("behind", 80, 24)
                self.feed(prompt, self.again(lines, 80, 24, at))
                self.assertIsNone(self.after(prompt))
        # what cmd reads is the line behind the prompt as before
        for keys, line, known in (((None,), "dir", "idle"), ((None,), "for %i in (1) do x", None),
                                  (("dir",), "dir", "idle")):
            with self.subTest(line=line, keys=keys):
                prompt = began(None)
                self.assertEqual(self.after(prompt), "idle")
                prompt.resized(80, 24)
                self.feed(prompt, again)
                self.assertEqual(prompt.look(), "idle")
                for key in keys:
                    prompt.key(key)
                prompt.line()
                self.feed(prompt, line + "\r\nout\r\nC:\\>" + self.B)
                self.assertEqual(self.after(prompt), known)

    def test_a_prompt_that_is_longer_than_the_terminal_is_wide(self):
        """Windows breaks it anew for every width, and says that to nobody."""
        path = "C:\\" + "long name " * 10 + "end"
        for ask in (path + ">", path + "\r\n>", path + "\r\n", path + "\r\n" + path + ">"):
            for sizes in (((60, 24),), ((25, 24), (90, 9)), ((120, 24),), ((40, 9),), ((40, 5),), ((20, 24), (113, 24))):
                with self.subTest(ask=ask[-20:], sizes=sizes):
                    prompt = self.prompt("old\r\n\r\n\x1b]133;A\x1b\\" + ask + self.B)
                    self.assertEqual(prompt.look(), "soon")
                    for cols, rows in sizes:
                        # on a low screen the last rows are seen, and the first
                        # of them can be the rest of a line
                        cells = [[line[n:n + cols] for n in range(0, len(line), cols)] or [""]
                                 for line in ["old", ""] + ask.split("\r\n")]
                        while sum(map(len, cells)) > rows:
                            del cells[0][0]
                            if not cells[0]:
                                del cells[0]
                        high = sum(map(len, cells))
                        self.sized(prompt, cols, rows, (["".join(line) for line in cells],
                                                        (high, len(cells[-1][-1]) + 1)))
                    self.assertEqual(self.after(prompt), "idle")
                    self.assertEqual(prompt.said, None)

    def test_a_size_makes_nothing_better(self):
        """What waits for a line is a program, whatever its last row looks
        like: it stays one with every size."""
        sizes = (60, 9), (77, 13), (80, 24)
        ask = "\x1b]133;A\x1b\\%s" + self.B
        for name, first, said in (
                ("a batch file that shows its commands", "C:\\>", "x.bat\r\n\r\n" + ask % "C:\\>"
                 + "set /p x=C:\\> \r\nC:\\>"),
                ("a second cmd", "C:\\>", "cmd /d /k prompt $P$G\r\n\r\nC:\\>"),
                ("a last row that is empty", "C:\\\r\n", "prog\r\nwhat now\r\n"),
                ("one that says nothing", "C:\\\r\n", "prog\r\n"),
                ("one that draws the screen as it was", "C:\\>", "prog\r\n\x1b[2J\x1b[Hold\r\nC:\\>")):
            with self.subTest(name):
                prompt = self.prompt("old\r\n" + ask % first)
                self.assertEqual(self.after(prompt), "idle")
                prompt.key("x")
                prompt.line()
                self.feed(prompt, said)
                self.assertIsNone(self.after(prompt))
                for size in sizes:
                    self.sized(prompt, *size)
                    self.assertIsNone(self.after(prompt))
                self.feed(prompt, "\r\n" + ask % first)
                if name != "a batch file that shows its commands":
                    self.assertEqual(self.after(prompt), "idle")
        # a mark has come and something behind it, before any line: what the
        # user has cmd run at its start
        for said in ("set /p x=C:\\>\r\nC:\\>", "x\r\nC:\\>", "x\x1b[2J\x1b[Hold\r\nC:\\>"):
            prompt = self.prompt("old\r\n" + ask % "C:\\>" + said)
            self.assertIsNone(self.after(prompt))
            for size in sizes:
                self.sized(prompt, *size)
                self.assertIsNone(self.after(prompt))
        # and what it wrote before the size is seen with that for the first time
        prompt = self.prompt("old\r\n" + ask % "C:\\\r\n")
        prompt.resized(80, 24)
        self.feed(prompt, self.again(["old", "C:\\", "what now"], 80, 24, (4, 1)))
        self.assertIsNone(self.after(prompt))
        prompt = self.prompt("top\r\nan old\r\n" + ask % "C:\\>")
        prompt.resized(80, 24)
        self.feed(prompt, self.again(["top", "old", "C:\\>"], 80, 24, (3, 5)))
        self.assertIsNone(self.after(prompt))
        prompt = self.prompt("old\r\n" + ask % "C:\\\x1b[3;1H")      # Windows can say a new line so
        prompt.resized(80, 24)
        self.feed(prompt, self.again(["C:\\", "C:\\"], 80, 24, (3, 1)))
        self.assertIsNone(self.after(prompt))
        # that was about the prompt of then: the next one is not looked at so
        prompt = self.prompt("old\r\n" + ask % "C:\\\r\n")
        self.sized(prompt, 80, 24)
        self.assertEqual(self.after(prompt), "idle")
        self.sized(prompt, 80, 1, ([""], None))
        prompt.key("x")
        prompt.line()
        self.feed(prompt, "x\r\n" + ask % "C:\\\r\n")
        self.assertEqual(self.after(prompt), "idle")
        # where nothing of the prompt is to be seen
        prompt = self.prompt("old\r\n" + ask % "C:\\\r\n")
        self.sized(prompt, 80, 1, ([""], None))
        self.assertIsNone(self.after(prompt))
        # the screen of a size that came before a line does not come behind it
        prompt = self.prompt("old\r\n" + ask % "C:\\>")
        prompt.resized(80, 24)
        prompt.key("x")
        prompt.line()
        self.feed(prompt, "x\r\n" + ask % "C:\\>" + self.again(["old", "C:\\>x", "C:\\>"], 80, 24, (3, 5)))
        self.assertIsNone(self.after(prompt))
        # nor does a size count behind a line that is not known to be done
        prompt = self.prompt("old\r\n" + ask % "C:\\>")
        self.assertEqual(self.after(prompt), "idle")
        prompt.key("x")
        prompt.line()
        self.feed(prompt, "x\r\n" + ask % "C:\\>")
        self.assertEqual(prompt.look(), "soon")
        self.sized(prompt, 80, 24)
        self.assertIsNone(self.after(prompt))
        # a line went to the shell after the size
        prompt = self.prompt("old\r\n" + ask % "C:\\>")
        self.assertEqual(self.after(prompt), "idle")
        prompt.resized(80, 24)
        prompt.line()
        self.feed(prompt, self.again(["old", "C:\\>"], 80, 24, (2, 5)))
        self.assertIsNone(self.after(prompt))

    def test_a_line_that_is_not_on_the_screen(self):
        """``cls`` clears it before the emulator had it."""
        for keys, known in ((("cls",), True), (("c", "l", "x", "\b", "s"), True), ((), True),
                            (("for %i in (1) do x",), False), (("cl", None, "s"), False)):
            for told in ("\x1b[2J\x1b[H", "\x1b[H\x1b[K\r\n\x1b[K\r\n"):
                with self.subTest(keys=keys, told=told):
                    prompt = self.prompt("\r\n" * 5 + ">" + self.B)
                    self.assertEqual(self.after(prompt), "idle")
                    for key in keys:
                        prompt.key(key)
                    prompt.line()
                    self.feed(prompt, told, ">" + self.B)
                    self.assertEqual(self.after(prompt), "idle" if known else None)
        # typed while something ran: it may have taken a part of it
        prompt = self.idle()
        prompt.line()
        prompt.key("xfor")
        self.feed(prompt, "\r\n>" + self.B)
        prompt.line()
        self.feed(prompt, "\x1b[2J\x1b[H>" + self.B)
        self.assertIsNone(self.after(prompt))

    def test_a_loop_that_is_taken_away(self):
        prompt = self.idle()
        prompt.key("for %i in (1) do x")
        self.feed(prompt, "for %i in (1) do x")
        prompt.interrupt()
        self.feed(prompt, "^C\r\n\r\n>" + self.B)
        self.assertEqual(self.after(prompt), "idle")
        prompt.line()                           # and one that is not
        self.feed(prompt, "for %i in (1) do x" + self.NEXT)
        self.assertIsNone(self.after(prompt))
        prompt.command("tok.1")                 # the user may know better than the title
        self.assertIsNone(self.after(prompt))
        prompt.trust()
        self.assertEqual(prompt.look(), "idle")

    def test_a_line_that_was_begun(self):
        prompt = self.idle()
        prompt.key()
        self.feed(prompt, "dir")
        self.assertEqual(prompt.look(), "idle")         # it is the line, not a command
        prompt.interrupt()
        self.assertIsNone(self.after(prompt))


class Expansion(unittest.TestCase):
    """The placeholders of a menu entry."""

    def expand(self, command, shell=SH, current="a b", marked=("x", "-y", "it's")):
        return usermenu.expand(command, shell, current, "/here", "/the other", list(marked))

    def test_the_table(self):
        for command, line, files in (
                ("vim !.!", "vim 'a b'", 1), ("ls !/", "ls /here", 0),
                ("diff !/ !#/", "diff /here '/the other'", 0),
                ("tar c !&", "tar c x ./-y 'it'\\''s'", 3), ("echo hi!!", "echo hi!", 0),
                ("echo hi! !x", "echo hi! !x", 0), ("cat !/!.!", "cat /here'a b'", 1),
                ("echo !!.!", "echo !.!", 0), ("a !.!.bak", "a 'a b'.bak", 1)):
            with self.subTest(command=command):
                self.assertEqual(self.expand(command), (line, files))
        self.assertEqual(self.expand("type !.! !&", CMD, marked=("50%", "a&b")),
                         ('type "a b" "50"^%"" "a&b"', 2))
        self.assertEqual(self.expand("rm !&", marked=()), ("rm 'a b'", 1))
        odd = ("+x", "@list", "-rf", "--", "+")
        self.assertEqual(self.expand("p !&", marked=odd), ("p ./+x ./@list ./-rf ./-- ./+", 5))
        self.assertEqual(self.expand("p !&", CMD, marked=odd),
                         ('p ".\\+x" .\\@list .\\-rf .\\-- ".\\+"', 5))
        self.assertEqual(self.expand("p out\\!& x", CMD, marked=("a b", "c")),
                         ('p "out\\a b" c x', 2))
        self.assertEqual(self.expand("p !/\\!.! !.!", CMD), ('p "\\here\\a b" "a b"', 1))
        self.assertEqual(self.expand("p !.!>o", current="2"), ("p '2'>o", 1))
        self.assertEqual(self.expand("p !.!>o", CMD, current="2"), ('p "2">o', 1))
        self.assertEqual(self.expand("sh -c 'p \"$1\"' _ !.!"), ("sh -c 'p \"$1\"' _ 'a b'", 1))
        self.assertEqual(self.expand("p !.!", current="@list"), ("p ./@list", 1))

    def test_what_has_no_value(self):
        for command, current, marked in (("a !.!", None, ("x",)), ("a !&", None, ()),
                                         ("a !.!", "a\n", ()), ("a !&", "a", ("b", "c\0"))):
            with self.subTest(command=command, current=current):
                self.assertRaises(usermenu.Refused, self.expand, command, SH, current, marked)
        self.assertRaises(usermenu.Refused, self.expand, "a !.!", CMD, 'a"b')
        self.assertRaises(usermenu.Refused, usermenu.expand, "a !#/", SH, "x", "/here", None, [])

    def test_the_menu_of_a_folder_behind_a_link(self):
        """It is read by the way the panel has: after a yes, and not before."""
        asked = []

        class Reader:
            def read(self, offset, size):
                return b'{"items": [{"title": "t", "command": "c"}]}'

            def close(self):
                pass

        class Asked:
            def stat(self, at, follow=False, away=()):
                asked.append(("stat", follow, away))
                return ("x", 3, 0, 0, 0, 0)

            def reader(self, at, away=()):
                asked.append(("reader", away))
                return Reader()
        app = mock.Mock(core=core, engine=Asked())
        at = core.loc_join(core.loc_local(os.getcwd()), usermenu.LOCAL)
        for away in ((), (("link", "text"),)):
            del asked[:]
            self.assertEqual(usermenu.read_local(app, at, away), [("t", None, "c")])
            self.assertEqual(asked, [("stat", False, away), ("reader", away)])

    def test_a_name_never_stands_inside_quotes(self):
        for shell, command in ((SH, "sh -c 'cat !.!'"), (SH, 'sh -c "cat !.!"'), (SH, "a \\!.!"),
                               (SH, "`cat !&`"), (SH, "a $!.!"), (CMD, 'cmd /c "type !.!"'),
                               (CMD, "a ^!.!"), (SH, "echo 'a !&"), (CMD, 'echo "!/"'),
                               (CMD, 'log ^" !.! ^"'), (CMD, 'p "C:\\d\\" !.!'),
                               (CMD, "for /r . %a in (!.!) do p %a"), (SH, "[[ -n x && 1 -eq !.! ]]")):
            with self.subTest(command=command):
                self.assertRaises(usermenu.Refused, self.expand, command, shell)

    def test_the_file(self):
        good = {"title": "T", "command": "c"}
        self.assertEqual(usermenu.parse({"version": 1, "items": [good, dict(good, hotkey="k")]}, "n"),
                         [("T", None, "c"), ("T", "k", "c")])
        for data in (None, [], {}, {"items": 1}, {"version": 2, "items": []},
                     {"items": [good] * 201}, {"items": [1]}, {"items": [{"title": "x"}]},
                     {"items": [dict(good, title="a\nb")]}, {"items": [dict(good, command="a\rb")]},
                     {"items": [dict(good, command=" ")]}, {"items": [dict(good, title="x" * 101)]},
                     {"items": [dict(good, hotkey="ab")]}, {"items": [dict(good, hotkey=" ")]},
                     {"items": [dict(good, hotkey="a"), dict(good, hotkey="A")]}):
            with self.subTest(data=str(data)[:60]):
                self.assertRaises(usermenu.Refused, usermenu.parse, data, "n")


# ---------------------------------------------------------------------------
# the line
# ---------------------------------------------------------------------------

class Line(ShellCase):
    """Keys that need no shell."""

    def test_the_row(self):
        s = self.screen()
        rows = self.rows(s)
        line = s.app.command_line
        self.assertEqual((line.x, line.y, line.w), (0, self.SIZE[1] - 2, self.SIZE[0]))
        self.assertIn(">", rows[-2])
        self.assertIn("a>", rows[-2])
        self.type(s, "dir x")
        self.assertIn("dir x", self.rows(s)[-2])
        self.assertIsNone(s.app.console.term)               # nothing was started for that

    def test_what_is_typed_and_edited(self):
        s = self.screen()
        line, at = s.app.command_line, s.cursor()
        self.type(s, " a b*", "LEFT", "LEFT", "x", "HOME", "DELETE", "END", "BACKSPACE", "+", "-")
        self.assertEqual((line.value, s.cursor(), s.marked()), ("a xb+-", at, []))
        s.play("DOWN")                                      # the panel keeps its own keys
        self.assertNotEqual(s.cursor(), at)
        s.play("CTRL_Z", "ESCAPE")
        self.assertEqual(line.value, "")
        s.play("CTRL_Z")                                    # an empty line has no such key
        self.assertEqual(line.value, "")

    def test_a_name_goes_to_the_word_it_is_put_in(self):
        with open(self.path("a", "two parts"), "w"):
            pass
        s = self.screen()
        lead = "p out" + os.sep
        s.app.command_line.set(lead + " end")
        s.play(s.to("two parts"), "HOME", *["RIGHT"] * len(lead))
        self.assertEqual(s.app.command_line.caret, len(lead))
        s.play("CTRL_ENTER")
        self.assertEqual(s.app.command_line.value,
                         'p "out\\two parts"  end' if WINDOWS else "p out/'two parts'  end")

    def test_no_name_comes_from_a_panel_without_commands(self):
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("t.txt", "x")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"))
        self.assertIn("t.txt", s.names())
        s.play("CTRL_ENTER", "CTRL_P", "CTRL_F", "CTRL_[", "CTRL_]")
        self.assertEqual(s.app.command_line.value, "")

    def test_the_panel_has_its_keys_while_the_line_is_empty(self):
        s = self.screen()
        s.play("END")
        last = s.cursor()
        s.play("HOME")
        self.assertNotEqual(s.cursor(), last)
        s.play("+")                                         # the mask
        self.assertEqual((s.app.command_line.value, s.marked()), ("", []))
        s.play("*")
        self.assertEqual((s.app.command_line.value, len(s.marked()) > 0), ("", True))

    def test_the_quick_search_goes_before_the_line(self):
        s = self.screen()
        s.play("ALT_t", "h")
        self.assertEqual((s.cursor(), s.app.command_line.value), ("three.py", ""))
        s.play("ESCAPE", "h")
        self.assertEqual(s.app.command_line.value, "h")

    def test_a_paste(self):
        s = self.screen()
        s.play(("PASTE", "echo a\r\necho b\x1b\n"))
        line = s.app.command_line
        self.assertNotIn("\n", line.value)
        self.assertTrue(line.value.isprintable())
        self.assertTrue(line.value.startswith("echo a"))
        self.assertIsNone(s.app.console.term)
        s.play(("PASTE", "x" * 9000))
        self.assertEqual(len(line.value), CommandLine.MOST)

    def test_a_double_click_opens_the_row_and_runs_nothing(self):
        s = self.screen()
        self.type(s, "echo no")
        s.play()
        x, y = s.frames[-1].find("sub")
        s.run([[("MOUSE_DOWN", x, y, 0)], [("MOUSE_UP", x, y, 0)], [("MOUSE_DOWN", x, y, 0)],
               [("MOUSE_UP", x, y, 0)]], max_ticks=2)
        s.play()
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        self.assertIsNone(s.app.console.term)
        self.assertEqual(s.app.command_line.value, "echo no")

    def test_only_the_panels_have_the_line(self):
        s = self.screen()
        s.play(s.to("one.txt"), "F3")
        self.assertTrue(s.app.command_line.hidden)
        self.assertEqual(s.app.desk.h, self.SIZE[1] - 2)
        s.play("a", "ESCAPE")
        self.assertEqual((s.app.command_line.hidden, s.app.command_line.value), (False, ""))
        self.assertEqual(s.app.desk.h, self.SIZE[1] - 3)

    # ---- names -----------------------------------------------------------------------------
    def test_the_insert_keys(self):
        self.file(os.path.join("a", "two words"), 1)
        s = self.screen()
        shell, line = s.app.console.shell, s.app.command_line
        here, there = self.path("a"), self.path("b")
        s.play(s.to("two words"), "CTRL_ENTER")
        self.assertEqual(line.value, shell.word("two words") + " ")
        s.play("ESCAPE", "CTRL_P")                          # the same for other terminals
        self.assertEqual(line.value, shell.word("two words") + " ")
        s.play("ESCAPE", "CTRL_F", "CTRL_[", "CTRL_]", "\x1d")
        self.assertEqual(line.value, "".join(shell.word(w) + " " for w in (
            os.path.join(here, "two words"), here, there, there)))
        s.play("ESCAPE", "HOME", "CTRL_ENTER")              # ".."
        self.assertEqual(line.value, shell.word("..") + " ")
        s.play("ESCAPE", '"', "CTRL_ENTER")                 # quotes that are open
        self.assertEqual(line.value, '"')
        self.said(s, "is not safe: quotes")

    def test_the_place_of_a_name_is_where_the_selection_begins(self):
        self.file(os.path.join("a", "two words"), 1)
        s = self.screen()
        line = s.app.command_line
        line.set('echo "a" ')
        line.caret = 7                                      # after: echo "a
        s.play(s.to("two words"), "SHIFT_RIGHT", "SHIFT_RIGHT", "CTRL_ENTER")
        self.assertEqual(line.value, 'echo "a" ')
        self.said(s, "is not safe: quotes")
        s.play("END", *["SHIFT_LEFT"] * 4)
        s.play("CTRL_ENTER")
        self.assertEqual(line.value, "echo " + s.app.console.shell.word("two words") + " ")

    @unittest.skipIf(WINDOWS, "no such name on a Windows disk")
    def test_a_name_no_shell_can_read(self):
        with open(self.path("a", "end\n"), "w"):
            pass
        s = self.screen()
        s.play(s.to("end\n"), "CTRL_ENTER")
        self.assertEqual(s.app.command_line.value, "")
        self.said(s, "cannot be written for the shell")

    def test_no_name_of_an_archive_and_no_command_in_one(self):
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("in & side", b"x")
        s = self.screen(core.loc_archive(self.loc("a", "z.zip"), "zip"), self.loc("b"))
        self.assertIn("commands need a folder of the disk", self.rows(s)[-2])
        s.play(s.to("in & side"), "CTRL_ENTER", "CTRL_P", "CTRL_F", "CTRL_[", "CTRL_]", "CTRL_G",
               "F2")
        self.assertEqual((s.app.command_line.value, s.app.overlay), ("", None))
        s.play(("PASTE", "echo x"))
        self.assertEqual(s.app.command_line.value, "")
        # a text that is there already stays, and does not run
        s.app.command_line.set("echo no")
        s.play("ENTER")
        self.assertEqual((s.app.command_line.value, s.app.console.term), ("echo no", None))
        # nor does the name of an archive in the other panel get in
        s.play("ESCAPE", "TAB", "CTRL_]")
        self.assertEqual(s.app.command_line.value, "")
        s.play("CTRL_[")
        self.assertNotEqual(s.app.command_line.value, "")

    def test_a_panel_that_is_not_open(self):
        eng = self.counting(self.loc("a", "sub"))
        state.save("panels", {"version": 1, "active": 0, "panes": [
            {"tab": 0, "tabs": [{"location": self.loc("a", "sub", "deep")}]},
            {"tab": 0, "tabs": [{"location": self.loc("b")}]}]})
        s = self.again()
        self.assertTrue(s.left.held)
        self.assertIn("not open", self.rows(s)[-2])
        s.play("x", "CTRL_[", "F2", ("PASTE", "x"))
        s.app.command_line.set("echo x")
        s.play("ENTER")
        self.assertEqual((s.app.command_line.value, s.app.console.term), ("echo x", None))
        self.assertNotIn(self.loc("a", "sub", "deep"), eng.listed)
        s.play("ESCAPE", "TAB", "CTRL_]")                   # nor from the other side
        self.assertEqual(s.app.command_line.value, "")

    # ---- completion ------------------------------------------------------------------------------
    def test_completion(self):
        self.file(os.path.join("a", "two words"), 1)
        s = self.screen()
        shell, line = s.app.console.shell, s.app.command_line
        self.type(s, "type on", "CTRL_K")
        self.assertEqual(line.value, "type one.txt")
        s.play("ESCAPE", *"type su")
        s.play("CTRL_K")
        self.assertEqual(line.value, "type sub")
        s.play(os.sep, "CTRL_K")
        self.assertEqual(line.value, "type sub%sdeep" % os.sep)
        s.play("ESCAPE", *"type tw")
        s.play("CTRL_K", s.shot, "DOWN", "ENTER")
        self.assertIsNotNone(s.shots[-1].find("two.txt"))
        self.assertIn(line.value, ("type two.txt", "type " + shell.word("two words")))
        s.play("ESCAPE", *"type zz")
        s.play("CTRL_K")
        self.assertEqual(line.value, "type zz")
        self.said(s, "Nothing goes on")

    def test_a_completion_that_comes_too_late(self):
        s = self.screen()
        self.type(s, "type on")
        s.patient = False
        s.run([["CTRL_K", "x"]], max_ticks=2)               # the next key is there already
        s.patient = True
        s.play()
        self.assertEqual(s.app.command_line.value, "type onx")

    def test_completion_from_the_history(self):
        state.save(CommandHistory.STATE, {"version": 1, "commands": ["git status", "git log"]})
        s = self.screen()
        self.type(s, "git l", "CTRL_K")
        self.assertEqual(s.app.command_line.value, "git log")

    def test_completion_does_not_ask_a_server(self):
        eng = self.counting(self.loc("a", "sub"))
        s = self.screen()
        self.type(s, "type sub" + os.sep, "CTRL_K")
        self.assertNotIn(self.loc("a", "sub"), eng.listed)
        self.assertEqual(s.app.command_line.value, "type sub" + os.sep)

    # ---- the history ---------------------------------------------------------------------------------
    def test_the_history_keys(self):
        state.save(CommandHistory.STATE, {"version": 1, "commands": ["three", "two", "one"]})
        s = self.screen()
        line, seen = s.app.command_line, []
        self.type(s, "now")
        for key in ("CTRL_E", "CTRL_E", "CTRL_E", "CTRL_E", "CTRL_X", "CTRL_X", "CTRL_X", "CTRL_X"):
            s.play(key)
            seen.append(line.value)
        self.assertEqual(seen, ["three", "two", "one", "one", "two", "three", "now", "now"])
        s.play("ESCAPE", "ALT_F8", "DOWN", "ENTER")
        self.assertEqual((line.value, s.app.console.term), ("two", None))
        s.play("ESCAPE", "ALT_F8", "DELETE", "ESCAPE")
        s.app.save_state()
        self.assertEqual(state.load(CommandHistory.STATE)["commands"], ["two", "one"])

    def test_what_the_history_keeps(self):
        state.save(CommandHistory.STATE, {"version": 1, "more": 1, "commands": [
            "ok", 5, "", "a\nb", "x" * 9000]})
        s = self.screen()
        history = CommandHistory()
        self.assertEqual(history.commands, ["ok"])
        for command in ("a", " secret", "b ", "a"):
            history.add(command)
        self.assertEqual(history.commands, ["a", "b", "ok"])
        for i in range(600):
            history.add("c%d" % i)
        self.assertEqual(len(history.commands), CommandHistory.KEPT)
        history.save(s.app)
        kept = state.load(CommandHistory.STATE)
        self.assertEqual((len(kept["commands"]), kept["more"]), (CommandHistory.KEPT, 1))

    def test_a_masked_field_is_no_command(self):
        s = self.screen()
        got = []
        s.play(lambda s: s.app.post(lambda: got.append(s.app.input_box("t", "p", masked=True))),
               *"secret", "ENTER")
        s.app.save_state()
        self.assertEqual((got, s.app.command_line.value), (["secret"], ""))
        self.assertNotIn("secret", json.dumps(state.load(CommandHistory.STATE) or {}))

    # ---- cd and the prefixes -------------------------------------------------------------------------------
    def test_cd_moves_the_panel(self):
        self.folder(os.path.join("a", "two words"))
        s = self.screen()
        for said, at in (("cd sub", ("a", "sub")), ("cd ..", ("a",)), ("cd -", ("a", "sub")),
                         ("cd ..", ("a",)), ('cd "two words"', ("a", "two words")), ("cd ..", ("a",)),
                         ("cd nosuch", ("a",)), ("cd " + shells.here().word(self.path("b")), ("b",))):
            self.type(s, said, "ENTER")
            with self.subTest(said=said):
                self.assertEqual((s.left.location, s.app.command_line.value), (self.loc(*at), ""))
        self.assertEqual((s.app.console.term, s.right.location), (None, self.loc("b")))
        self.type(s, "cd ~", "ENTER")
        self.assertEqual(s.left.location, core.loc_local(os.path.expanduser("~")))

    def test_a_typed_cd_is_a_named_place(self):
        eng = self.counting(self.loc("a", "sub"))
        s = self.screen()
        self.type(s, "cd sub", "ENTER")
        self.assertEqual((s.left.location, s.left.held), (self.loc("a", "sub"), False))
        self.assertIn(self.loc("a", "sub"), eng.listed)

    def test_the_prefixes(self):
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("in/side", b"x")
        with tarfile.open(self.path("a", "t.tar"), "w") as t:
            t.add(self.path("a", "one.txt"), "one.txt")
        s = self.screen()
        self.type(s, "zip:z.zip", "ENTER")
        self.assertEqual(s.left.location, core.loc_archive(self.loc("a", "z.zip"), "zip"))
        s.play("CTRL_PGUP")
        self.type(s, "tar:t.tar", "ENTER")
        self.assertEqual(s.names(s.left)[-1], "one.txt")
        s.play("CTRL_PGUP")
        self.type(s, "zip:" + self.path("a", "z.zip") + "!/in", "ENTER")
        self.assertEqual(s.names(s.left)[-1], "side")
        s.play("CTRL_PGUP", "CTRL_PGUP")
        self.assertEqual(s.left.location, self.loc("a"))
        self.type(s, "view:one.txt", "ENTER")
        self.assertFalse(s.app.front.editing)
        s.play("ESCAPE")
        self.type(s, 'edit:"two.txt"', "ENTER")
        self.assertTrue(s.app.front.editing)
        s.play("ESCAPE")
        self.type(s, "view:", "ENTER")
        self.assertIs(s.app.host, s.app.panels)
        self.assertIsNone(s.app.console.term)

    def test_a_feature_can_take_a_prefix(self):
        s = self.screen()
        got = []
        s.app.prefixes["tmp"] = lambda app, pane, rest: got.append((pane, rest))
        self.type(s, "tmp: 1 ", "ENTER")
        self.assertEqual((got, s.app.command_line.value), ([(s.left, "1")], ""))

    def test_with_a_text_in_the_line_a_panel_is_held_and_not_asked(self):
        eng = self.counting(self.loc("a", "sub"))
        s = self.screen()
        self.type(s, "echo ")
        s.play(lambda s: s.pane.go(self.loc("a", "sub", "deep")), "y")
        self.assertEqual((s.app.overlay, s.left.held), (None, True))
        self.assertNotIn(self.loc("a", "sub", "deep"), eng.listed)
        self.assertEqual(s.app.command_line.value, "echo ")


# ---------------------------------------------------------------------------
# the shell
# ---------------------------------------------------------------------------

class Keys(ShellCase):
    """The keys of the command line on texts that are not read here."""

    LINES = ("$(cat ", "`", "((", "!x", "#", "ls;$(cat ", "ls|$(", "echo x >&$(", "echo $(cat ")

    def test_a_name_behind_a_text_that_is_not_read(self):
        s = self.screen()
        for shell in (SH, CMD):
            with mock.patch.object(s.app.console, "shell", shell):
                for said in self.LINES:
                    for key in ("CTRL_ENTER", "CTRL_F", "CTRL_[", "CTRL_K"):
                        with self.subTest(sh=shell is SH, said=said, key=key):
                            s.app._toasts.clear()
                            s.app.command_line.set(said)
                            s.play(s.to("one.txt"), key)
                            self.assertNotIn("failed", " ".join(t[0] if isinstance(t, tuple) else str(t)
                                                                for t in s.app._toasts))
                            if shell is SH:
                                self.assertEqual(s.app.command_line.value, said)

    def test_a_fault_in_them_does_not_end_connav(self):
        s = self.screen()
        for name, key in (("put", "CTRL_ENTER"), ("put", "CTRL_F"), ("put", "CTRL_["),
                          ("tail", "CTRL_K"), ("cd_of", "ENTER")):
            with self.subTest(key=key), mock.patch.object(
                    type(s.app.console.shell), name, side_effect=IndexError("told")):
                s.app._toasts.clear()
                s.app.command_line.set("echo x")
                s.play(s.to("one.txt"), key, s.shot)
                self.said(s, "Something in ConNAV failed: IndexError: told")
                self.assertEqual(s.app.command_line.value, "echo x")
        # and in what comes back from a worker
        with mock.patch.object(type(s.app.console.shell), "word", side_effect=IndexError("late")):
            s.app.command_line.set("echo on")
            s.play("CTRL_K")
            s.until(lambda: not s.app.working)
            s.play()
            self.said(s, "Something in ConNAV failed: IndexError: late")
            self.assertEqual(s.app.command_line.value, "echo on")


class Shell(ShellCase):
    def test_a_command_and_the_way_back(self):
        s = self.screen()
        s.play(s.to("two.txt"), "INSERT")
        was = (s.left.location, s.cursor(), s.marked(), s.names(s.left))
        self.type(s, "echo hi", "ENTER")
        self.see(s, "hi")
        self.assertTrue(s.app.console.front)
        self.assertEqual(s.app.command_line.value, "")
        self.assertIn("all other keys go to the shell", self.rows(s)[-1])
        self.assertEqual(s.app.desk.h, self.SIZE[1] - 2)
        s.play("CTRL_O")
        self.assertIs(s.app.host, s.app.panels)
        self.assertEqual((s.left.location, s.cursor(), s.marked(), s.names(s.left)), was)
        self.assertIn("Help", self.rows(s)[-1])
        s.play("CTRL_O")
        self.see(s, "hi")
        # what is typed now is for the shell
        self.type(s, "echo a" + ("^" if WINDOWS else "\\") + "b", "ENTER")
        self.see(s, "ab")
        s.play("CTRL_O")
        self.assertEqual((s.left.location, s.cursor(), s.marked(), s.names(s.left)), was)

    def test_control_o_before_any_command(self):
        s = self.screen()
        s.play("CTRL_O")
        self.assertTrue(s.app.console.front)
        s.play("F1", "TAB")                                 # no key of ConNAV's
        self.assertIsNone(s.app.overlay)
        s.play("CTRL_O")
        self.assertFalse(s.app.console.front)

    def test_the_command_runs_where_the_panel_is(self):
        names = NAMES if WINDOWS else NAMES + POSIX_NAMES
        names = [n for n in names if n not in ("  two blanks",)][::3]
        for name in names:
            os.mkdir(self.path("b", name))
        s = self.screen()
        s.play("CTRL_O", "CTRL_O")
        for i, name in enumerate(names):
            s.play(lambda s, name=name: s.left.go(core.loc_join(self.loc("b"), name)))
            self.assertEqual(s.left.location, core.loc_join(self.loc("b"), name))
            s.app.command_line.set(self.logger() + " x")
            s.play("ENTER")
            got = self.logged(s, i + 1)[-1]
            with self.subTest(name=name):
                self.assertEqual(got, [os.path.realpath(self.path("b", name)), "x"])
            self.rest(s)
            s.play("CTRL_O")

    def test_every_name_is_one_word(self):
        names = NAMES + (CMD_WORDS if WINDOWS else POSIX_NAMES)
        s = self.screen()
        shell, program = s.app.console.shell, self.logger()
        for i, name in enumerate(names):
            s.app.command_line.set("%s %s x" % (program, shell.word(name)))
            s.play("ENTER")
            got = self.logged(s, i + 1)[-1][1:]
            want = name if name[0] not in "-+@" and (WINDOWS or "=" not in name) else \
                os.path.join(".", name)
            with self.subTest(name=name):
                self.assertEqual(got, [want, "x"])
            self.rest(s)
            s.play("CTRL_O")

    def test_a_name_in_the_middle_of_a_word_is_one_argument(self):
        s = self.screen()
        shell, program = s.app.console.shell, self.logger()
        names = ["a b", "a", "it's", "a&b", "50% x", "-x", "x y" + os.sep, "a;b"]
        befores = ["out" + os.sep, "." + os.sep, "--to=", "pre", "'o t'/", '"o t"/']
        if WINDOWS:
            befores = ["out\\", ".\\", "--to=", "/o:", '"o t\\"', "o^&t\\", "a\\\\"]
        want, line = [], program
        for before in befores:
            for name in names:
                start, word = shell.put(line + " " + before, name)
                line = start + word
                lead = WINDOWS and before[-1] == "=" and name[0] == "-"     # a word ends at "="
                want.append(re.sub("['\"^]", "", before) + (".\\" if lead else "") + name)
            s.app.command_line.set(line)
            s.play("ENTER")
            with self.subTest(before=before):
                self.assertEqual(self.logged(s, befores.index(before) + 1)[-1][1:], want)
            self.rest(s)
            s.play("CTRL_O")
            want, line = [], program

    def test_a_name_behind_a_script_is_an_argument(self):
        name = "a[$(touch HIT)] `touch HIT` ';touch HIT;' \"b"
        found = {program: support.safe_shell(program)
                 for program in ("sh", "bash", "dash", "ash", "ksh", "mksh", "zsh")}
        found = {program: at for program, at in found.items() if at}
        if WINDOWS and not found:
            self.skipTest("no shell of the sh family in PATH, or only the one of WSL")
        for program, at in found.items():
            p = subprocess.run([at, "-c", 'printf %s "$1"', "_", name], cwd=self.path("a"),
                               stdout=subprocess.PIPE, timeout=20)
            with self.subTest(program=program):
                self.assertEqual(p.stdout.decode("utf-8"), name)
                self.assertFalse(os.path.exists(self.path("a", "HIT")))
                self.assertTrue(SH.whole(program + " -c 'x \"$1\"' _ "))
        if not WINDOWS:
            self.assertGreaterEqual(len(found), 2)

    def test_the_help_says_what_a_name_is(self):
        s = self.screen()
        said = " ".join(s.app._help_text(None, s.app))
        self.assertIn("what a program does with that word is not covered", said)
        self.assertIn("asks when it cannot tell", said)
        self.assertIn("split --filter=", said)
        self.assertIn("that ConNAV does not know", said)
        self.assertIn('In a batch file write %1 as it is, or "%~1".', said)
        self.assertIn("sh -c 'prog \"$1\"' _ !.!", said)

    def test_copy_mode(self):
        s = self.screen()
        self.type(s, "echo one", "ENTER")
        self.rest(s)
        s.play()
        self.assertIn("all other keys go to the shell", self.rows(s)[-1])
        s.play("SHIFT_PGUP")
        self.assertTrue(s.app.console.term.view.copy_mode)
        self.assertIn("Escape goes back to the shell", self.rows(s)[-1])
        s.play("ESCAPE")
        self.assertIn("all other keys go to the shell", self.rows(s)[-1])
        # leaving the shell ends it too
        s.play("SHIFT_PGUP", "CTRL_O", "CTRL_O")
        self.assertFalse(s.app.console.term.view.copy_mode)
        self.type(s, "echo tw" + ("^" if WINDOWS else "\\") + "o", "ENTER")
        self.see(s, "two")

    def test_the_menu_starts_the_shell_again(self):
        s = self.screen()
        self.assertIn("shell.restart", [it.get("action_id") for it in s.app.items_of("commands")])
        self.type(s, "echo one", "ENTER")
        self.rest(s)
        term = s.app.console.term
        s.play("CTRL_O", lambda s: s.app.post(s.app.run_action, "shell.restart"))
        self.assertIsNot(s.app.console.term, term)
        self.assertFalse(term.running)
        self.assertTrue(s.app.console.front)

    @unittest.skipUnless(WINDOWS, "a folder in use can be renamed there")
    def test_a_job_on_the_folder_of_the_shell(self):
        s = self.screen()
        self.go(s, "a", "sub", "deep")
        self.type(s, "echo one", "ENTER")
        self.rest(s)
        s.play("CTRL_O")
        self.go(s, "a")
        # a folder above it, by its new name; then another one by F8
        s.play(s.to("sub"), "SHIFT_F6", *["BACKSPACE"] * 3 + list("new") + ["ENTER"])
        s.until(lambda: os.path.isdir(self.path("a", "new")) and not s.app.board.running())
        self.assertFalse(os.path.exists(self.path("a", "sub")))
        self.assertIsNone(s.app.overlay)
        self.assertFalse(s.app.console.front)
        self.runs_in(s, self.path("a"))
        # one that is at work cannot be sent away: the question names it
        self.see(s, self.rows(s)[0].strip())
        s.play("CTRL_O")
        self.go(s, "a", "new", "deep")
        self.run_waiting(s)
        s.play("CTRL_O")
        self.go(s, "a", "new")
        for at, name in ((("a", "new"), "deep"), (("a",), "new")):
            self.go(s, *at)
            with self.subTest(name=name):
                s.play(s.to(name), "SHIFT_F6", *list("er") + ["ENTER", s.when(
                    lambda: s.app.overlay is not None and
                    any(e.asks for e in s.app.board.entries)), s.shot, "ESCAPE"])
                self.assertIsNotNone(s.shots[-1].find("The shell of ConNAV is in this folder"))
                s.until(lambda: not s.app.board.running())
        s.play("CTRL_O", "ENTER")
        self.rest(s)

    @unittest.skipUnless(WINDOWS, "a folder in use can be renamed there")
    def test_the_shell_is_away_before_the_job_begins(self):
        """A move, a rename and a delete; the job is not given to the engine
        while the shell may still be in the folder."""
        s = self.screen()
        s.play("CTRL_O")
        console, submit, seen = s.app.console, s.app.board.submit, []

        def spy(*args, **kw):
            seen.append((console.state, _console.places.folded(console.term.view.source.vt.cwd or "")))
            return submit(*args, **kw)
        home = _console.places.folded(self.path("home"))
        s.app.board.submit = spy
        for keys, gone in ((("SHIFT_F6", *["BACKSPACE"] * 3, *"new", "ENTER"), ("a", "sub")),
                           (("F6", "ENTER"), ("a", "new")),
                           (("SHIFT_DELETE", "LEFT", "ENTER"), ("a", "own"))):
            with self.subTest(gone=gone[-1]):
                if gone[-1] == "own":
                    os.makedirs(self.path("a", "own", "deep"))
                self.go(s, *gone, "deep")
                if s.app.console.front:
                    s.play("CTRL_O")
                self.type(s, "echo x", "ENTER")
                self.rest(s)
                self.assertTrue(console.holds(self.loc(*gone)))
                s.play("CTRL_O")
                self.go(s, "a")
                del seen[:]
                s.play("CTRL_R", s.to(gone[-1]), *keys)
                s.until(lambda: seen and not s.app.board.running())
                self.assertEqual(seen, [("idle", home)])
                self.assertFalse(os.path.exists(self.path(*gone)))

    @unittest.skipUnless(WINDOWS, "a folder in use can be renamed there")
    def test_a_line_begun_in_the_shell_is_not_touched_for_a_job(self):
        s = self.screen()
        s.play(lambda s: s.app.console.start(s.left))
        # before the shell has said anything ConNAV knows where it started it
        self.assertTrue(s.app.console.holds(self.loc("a")))
        self.assertFalse(s.app.console.holds(self.loc("b")))
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        self.type(s, "echo begun")
        s.play("CTRL_O")
        sent, then, write = [], [], s.app.console.term.write
        s.app.console.term.write = lambda data: sent.append(data) or write(data)
        s.app.console.make_way([self.loc("a")], lambda: then.append(1))
        self.assertEqual((sent, then), ([], [1]))

    def test_no_part_of_a_command_runs_in_another_folder(self):
        s = self.screen()
        self.type(s, "echo first", "ENTER")
        self.see(s, "first")
        self.rest(s)
        s.play("CTRL_O")
        s.play(lambda s: s.left.go(self.loc("a", "sub", "deep")))
        os.rmdir(self.path("a", "sub", "deep"))             # the panel does not know it yet
        ran = s.app.console.run("echo x> bad & echo y> bad2" if WINDOWS else
                                "echo x > bad ; echo y > bad2", s.left)
        self.assertTrue(ran)
        self.rest(s)
        for folder, _dirs, files in os.walk(self.path()):
            self.assertFalse({"bad", "bad2"} & set(files), folder)

    def test_a_line_that_was_begun_in_the_shell_is_not_run(self):
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        self.type(s, "echo no> begun.txt", "LEFT", "LEFT", "CTRL_O")
        self.type(s, self.logger() + " yes", "ENTER")
        self.assertEqual(self.logged(s, 1), [[os.path.realpath(self.path("a")), "yes"]])
        self.assertFalse(os.path.exists(self.path("a", "begun.txt")))

    # ---- when the shell waits ----------------------------------------------------
    def go(self, s, *at):
        s.play(lambda s: s.left.go(core.loc_join(self.loc(*at[:-1]), at[-1])))
        self.assertEqual(s.left.location, core.loc_join(self.loc(*at[:-1]), at[-1]))

    def runs_in(self, s, folder):
        """The next command runs in ``folder``, which is that of the panel."""
        if s.app.console.front:
            s.play("CTRL_O")
        s.until(lambda: not s.app.console.running or s.app.console.state == "idle")
        count = len(self.logged(s, 0))
        s.app.command_line.set(self.logger())
        s.play("ENTER")
        self.assertEqual(self.logged(s, count + 1)[count:], [[os.path.realpath(folder)]])
        self.rest(s)

    def test_the_folder_is_never_taken_from_what_the_shell_says(self):
        flag, script = self.path("flag"), self.path("bg.py")
        with open(script, "w", encoding="ascii") as f:
            f.write("import os, sys, time\nend = time.time() + 20\n"
                    "while not os.path.exists(%s) and time.time() < end:\n    time.sleep(0.01)\n"
                    "sys.stdout.buffer.write(b'\\x1b]7;' + %a + b'\\x1b\\\\')\n"
                    % (ascii(flag), os.path.realpath(self.path("b")).encode("utf-8")))
        s = self.screen()
        s.app.command_line.set("%s%s %s%s" % (
            "start /b " if WINDOWS else "", self.python, shells.here().word(script),
            "" if WINDOWS else " &"))
        s.play("ENTER")
        self.rest(s)
        open(flag, "w").close()
        there = os.path.realpath(self.path("b"))
        s.until(lambda: s.app.console.term.view.source.vt.cwd == there)
        self.assertEqual(core.loc_local(s.app.console.cwd), self.loc("a"))
        self.assertFalse(s.app.console.holds(self.loc("b")))
        s.play("CTRL_O")
        self.go(s, "b")
        self.runs_in(s, self.path("b"))

    def test_folders_whose_names_look_the_same(self):
        pairs = [("k", "\u212a")] if WINDOWS else [("a?b", "a\nb"), ("\ufffd", "\udcff")]
        s = self.screen()
        for pair in pairs:
            for name in pair:
                os.mkdir(self.path("b", name))
            for name in pair + pair[:1]:
                with self.subTest(name=ascii(name)):
                    self.go(s, "b", name)
                    self.runs_in(s, self.path("b", name))
                    s.play("CTRL_O")

    @unittest.skipIf(WINDOWS, "the folder of a shell cannot be renamed there")
    def test_another_folder_with_the_name_of_the_old_one(self):
        s = self.screen()
        self.go(s, "a", "sub")
        self.runs_in(s, self.path("a", "sub"))
        s.play("CTRL_O")
        os.rename(self.path("a", "sub"), self.path("a", "was"))
        os.mkdir(self.path("a", "sub"))
        self.runs_in(s, self.path("a", "sub"))

    @unittest.skipUnless(WINDOWS, "a name like any other")
    def test_a_folder_cmd_takes_for_another_one(self):
        for name in ("dir", "dir.", "two ", "two"):
            long = "\\\\?\\" + self.path("b", name)
            os.mkdir(long)
            self.addCleanup(support.patient, os.rmdir, long)    # the shell is ending
        for name, data in (("f", b"the other"), ("f.", b"this")):
            long = "\\\\?\\" + self.path("b", name)
            with open(long, "wb") as f:
                f.write(data)
            self.addCleanup(os.remove, long)
        s = self.screen()
        # however long the path is, the reason is there to read
        deep = "\\\\?\\" + self.path("b", "x" * 40, "y" * 40)
        os.makedirs(deep + "\\dir.")
        self.addCleanup(shutil.rmtree, os.path.dirname(deep), True)
        self.assertGreater(len(self.path("b", "x" * 40, "y" * 40, "dir.")), 100)
        for name in ("dir.", "two ", ("x" * 40, "y" * 40, "dir.")):
            self.go(s, "b", *(name if isinstance(name, tuple) else (name,)))
            s.app.command_line.set(self.logger())
            s.play("ENTER")
            with self.subTest(name=name):
                self.assertNotEqual(s.app.command_line.value, "")
                self.assertFalse(s.app.console.front)
                self.said(s, "takes a dot or a blank")
                s.app.command_line.set("")
                s.play("CTRL_[")
                self.assertEqual(s.app.command_line.value, "")
        self.assertEqual(self.logged(s, 0), [])
        got = []
        s.play(lambda s: _console.start_folder(s.app, s.left, got.append))
        self.assertEqual(got, [None])
        self.go(s, "b", "dir")
        self.runs_in(s, self.path("b", "dir"))
        s.play("CTRL_O")
        self.go(s, "b")
        s.play(s.to("f."), "CTRL_P")
        self.assertEqual(s.app.command_line.value, "")

    def test_nothing_is_sent_while_a_program_runs(self):
        script, got = self.path("ask.py"), self.path("got.txt")
        with open(script, "w", encoding="ascii") as f:
            f.write("print('ask' + 'ing', flush=True)\nline = input()\n"
                    "with open(%s, 'a') as f:\n    f.write(ascii(line) + '\\n')\n" % ascii(got))
        program = "%s %s" % (self.python, shells.here().word(script))

        def asked():
            try:
                with open(got, encoding="ascii") as f:
                    return f.read().split()
            except OSError:
                return []

        forms = (("for %%i in (1 2) do %s", 2), ("for /l %%i in (1,1,2) do %s", 2),
                 ("for %%i in (1 2) do @%s", 2), ("%s & echo b", 1), ("(%s)", 1),
                 ("(%s & echo b)", 1)) if WINDOWS else (
            ("for i in 1 2; do %s; done", 2), ("%s; echo b", 1), ("(%s)", 1),
            ("while %s; do break; done", 1), ("%s && echo b", 1))
        s = self.screen()
        done = 0
        for form, times in forms:
            with self.subTest(form=form):
                s.app.command_line.set(form % program)
                s.play("ENTER")
                for n in range(times):
                    # as soon as the program could read it, and once it is silent
                    del s.app._toasts[:]
                    s.until(lambda: self.rows(s).count("asking") > 0 and
                            s.app.console.state in ("busy", "unknown"))
                    for wait in (0, _prompt.QUIET + 0.1):
                        end = time.monotonic() + wait
                        s.until(lambda: time.monotonic() >= end)
                        # the end of the script closes the question
                        s.play(lambda s: s.app.post(s.app.console.run, "echo no", s.left))
                        self.assertIsNone(s.app.overlay)
                        self.assertTrue(s.app.console.busy)
                    s.play("ENTER")
                    done += 1
                    self.assertTrue(s.app.console.front)
                    seen = []
                    s.until(lambda: seen.append(s.app.console.state) or len(asked()) >= done)
                    if n + 1 < times:
                        end = time.monotonic() + 0.5
                        s.until(lambda: seen.append(s.app.console.state) or time.monotonic() > end)
                        self.assertNotIn("idle", seen)
                self.assertEqual(asked(), ["''"] * done)
                self.rest(s)
                s.until(lambda: s.app.console.state == "idle")
                self.type(s, "cls" if WINDOWS else "clear", "ENTER")
                self.rest(s)
                s.play("CTRL_O")

    def test_a_line_typed_while_another_one_runs(self):
        """The prompt between the two is no sign that the shell waits."""
        first = self.path("first.py")
        with open(first, "w", encoding="ascii") as f:
            f.write("import time\nprint('fir' + 'st', flush=True)\ntime.sleep(0.5)\n")
        second = self.waiting()
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        s.patient = False
        s.play(("PASTE", "%s %s" % (self.python, shells.here().word(first))), "ENTER")
        self.see(s, "first")
        s.play(("PASTE", second), "ENTER")
        self.see(s, "waiting")
        seen, end = set(), time.monotonic() + 2 * _prompt.SLOW + 0.3
        s.until(lambda: seen.add(s.app.console.state) or time.monotonic() > end)
        self.assertNotIn("idle", seen)
        self.assertTrue(s.app.console.busy)
        s.play("ENTER")
        self.see(s, "gone")
        s.patient = True
        # one Enter was for the program: only the user knows that
        self.asks(s, True)
        self.see(s, "NEXT")
        self.rest(s)
        self.assertTrue(self.tries(s))

    def test_what_the_loop_has_not_read_yet_counts(self):
        """Whoever asks what the shell does gets what is true now."""
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        s.patient = False
        self.type(s, "ping -n 2 127.0.0.1 >nul" if WINDOWS else "sleep 0.6", "ENTER")
        before, end = s.app.console.prompt.count, time.monotonic() + support.LIMIT
        while s.app.console.state != "idle" and time.monotonic() < end:
            time.sleep(0.01)                    # the loop does not run
        self.assertEqual(s.app.console.state, "idle")
        self.assertEqual(s.app.console.prompt.count, before + 1)
        s.patient = True

    def test_a_slow_prompt_after_a_line_that_was_begun(self):
        """Each Ctrl+C would interrupt what the prompt runs: one, and then
        its time."""
        s = self.screen()
        self.type(s, "echo hi", "ENTER")
        self.rest(s)
        if not WINDOWS:
            self.type(s, 'PROMPT_COMMAND="sleep 0.7;$PROMPT_COMMAND"', "ENTER")
            self.rest(s)
        self.type(s, "ab", "LEFT")
        wrote, term = [], s.app.console.term
        write = term.write
        with mock.patch.object(term, "write", lambda said: wrote.append(said) or write(said)):
            self.runs_in(s, self.path("a"))
        self.assertEqual(wrote.count(shells.INTERRUPT), 1)

    def test_a_program_in_the_background_that_prints(self):
        """What it writes after the prompt is not taken for a program that
        reads, and what cannot be known is asked."""
        script = self.path("back.py")
        with open(script, "w", encoding="ascii") as f:
            f.write("import time\ntime.sleep(0.4)\nprint('ba' + 'ck', flush=True)\n")
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        with mock.patch.object(_prompt, "SLOW", 1.5):       # it comes in that time
            s.play(("PASTE", ("start /b %s %s" if WINDOWS else "%s %s &")
                    % (self.python, shells.here().word(script))), "ENTER")
            s.until(lambda: any("back" in row for row in self.rows(s)))
            if WINDOWS:
                self.asks(s, True)
                self.see(s, "NEXT")
                self.rest(s)
        self.runs_in(s, self.path("a"))

    def test_the_question_when_it_changes_meanwhile(self):
        """The prompt came while the question was open, or the shell is
        another one: the first needs no more trust, the second gets nothing."""
        s = self.screen()
        self.run_waiting(s, False)
        s.until(lambda: s.app.console.state == "unknown")
        trusted = []
        prompt = s.app.console.prompt
        with mock.patch.object(prompt, "trust", lambda: trusted.append(1)):
            s.play(lambda s: s.app.post(s.app.console.run, "echo NEXT", s.left),
                   s.when(lambda: s.app.overlay is not None),
                   lambda s: s.app.console.term.view.sink("ENTER"),
                   s.when(lambda: s.app.console.state == "idle"), "LEFT", "ENTER")
        self.assertEqual(trusted, [])
        self.see(s, "NEXT")
        self.rest(s)
        s.play("CTRL_O")
        self.run_waiting(s, False)
        s.until(lambda: s.app.console.state == "unknown")
        ran = []
        s.play(lambda s: s.app.post(lambda: ran.append(s.app.console.run("echo NEXT", s.left))),
               s.when(lambda: s.app.overlay is not None),
               lambda s: s.app.console.term.view.sink("ENTER"),
               lambda s: s.app.console.end(),
               lambda s: s.app.console.start(s.left),
               s.when(lambda: s.app.console.state == "idle"), "LEFT", "ENTER")
        self.assertEqual(ran, [False])

    def test_two_commands_before_the_first_prompt(self):
        s = self.screen()
        s.app.command_line.set(self.waiting())
        s.patient = False
        s.play("ENTER")
        self.assertIsNotNone(s.app.console._line)
        self.assertFalse(s.app.console.run("echo no", s.left))
        s.patient = True
        self.see(s, "waiting")
        s.play("ENTER")
        self.see(s, "gone")

    def begun(self):
        """What can be left on the input line, and in which state of it."""
        begun = [("a", "b", "LEFT"), ("a", " ", "b", "HOME"), ("a", "ESCAPE"), ("ESCAPE",)]
        return begun if WINDOWS else begun + [
            ("a", "b", "ESCAPE", "b"), ("CTRL_R", "o", "l"), ("a", "CTRL_V"), ("a", "ESCAPE", "d"),
            ("a", "b", "CTRL_V", "ESCAPE", "LEFT"), ("ESCAPE", "3"), ("CTRL_X",), ("\x1b", "/", "o")]

    def test_a_line_that_was_begun_is_taken_away(self):
        s = self.screen()
        self.type(s, "echo OLDER>> older.txt", "ENTER")
        self.rest(s)
        for keys in self.begun():
            s.play(*keys)
            s.play("CTRL_O")
            with self.subTest(keys=keys):
                self.runs_in(s, self.path("a"))
        with open(self.path("a", "older.txt")) as f:
            self.assertEqual(len(f.read().split()), 1)

    def test_the_keys_that_come_while_a_command_waits(self):
        s = self.screen()
        self.type(s, "echo first", "ENTER")
        self.rest(s)
        s.play("x", "CTRL_O")
        script, got = self.path("read.py"), self.path("got.txt")
        with open(script, "w", encoding="ascii") as f:
            f.write("line = input()\nwith open(%s, 'w') as f:\n    f.write(line + '.')\n"
                    % ascii(got))
        s.app.command_line.set("%s %s" % (self.python, shells.here().word(script)))
        real, held = _console.Console._step, [True]
        with mock.patch.object(_console.Console, "_step",
                               lambda console: None if held else real(console)):
            s.patient = False
            s.play("ENTER")
            s.play("q", "r")
            self.assertIsNotNone(s.app.console._line)
            held.clear()
            s.patient = True
            s.play("ENTER")                                 # for the program, when it is there
            self.rest(s)
        with open(got, encoding="ascii") as f:
            self.assertEqual(f.read(), "qr.")

    @unittest.skipIf(WINDOWS, "the line editor of a sh")
    def test_the_keys_wait_until_the_shell_has_begun(self):
        """The line editor of the shell reads an Enter in another way than a
        program does: what is typed ahead is not sent before it is done."""
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        console, editing = s.app.console, [True]
        with mock.patch.object(console, "_editing", lambda: editing[0]), \
                mock.patch.object(_console, "BEGIN", 60):
            self.assertTrue(console.run(self.waiting(), s.left))
            s.patient = False
            s.play("ENTER")
            self.see(s, "waiting")
            later = time.monotonic() + 0.2
            s.until(lambda: time.monotonic() > later)
            self.assertIsNotNone(console._line)
            self.assertEqual(console._line.keys, ["ENTER"])
            editing[0] = False
            self.see(s, "gone")
        self.assertIsNone(console._line)
        s.patient = True

    def test_another_size_is_no_output_of_a_program(self):
        """Windows writes the screen again, without a mark."""
        s = self.screen()
        s.play("CTRL_O")
        console = s.app.console
        for before in ("", "echo one"):
            with self.subTest(before=before):
                if before:
                    self.type(s, before, "ENTER")
                s.until(lambda: console.state == "idle")
                for size in ((60, 9), (77, 13)):
                    pieces, later = console.prompt._pieces, time.monotonic() + 0.6
                    console.term.resize(*size)
                    s.until(lambda: console.prompt._pieces > pieces or time.monotonic() > later)
                    if WINDOWS:
                        self.assertGreater(console.prompt._pieces, pieces)
                    s.until(lambda: time.monotonic() > later)
                    self.assertEqual(console.state, "idle")
                s.play("CTRL_O")
        # but a program that was typed there is not taken for a shell that waits
        s.play("CTRL_O")
        self.type(s, self.waiting(), "ENTER")
        self.see(s, "waiting")
        console.term.resize(50, 9)
        later = time.monotonic() + 0.3
        s.until(lambda: time.monotonic() > later)
        self.assertNotIn(console.state, ("idle", "soon"))

    def test_a_prompt_without_the_mark(self):
        s = self.screen()
        self.type(s, "prompt $G" if WINDOWS else "PROMPT_COMMAND=", "ENTER")
        s.until(lambda: s.app.console.state == "unknown")
        self.assertTrue(s.app.console.busy)
        s.play("CTRL_O")
        s.app.command_line.set(self.logger())
        s.play("ENTER", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("The shell is silent"))
        self.assertNotEqual(s.app.command_line.value, "")
        s.play("ENTER", "y", "LEFT", "ENTER")
        self.assertEqual(len(self.logged(s, 1)), 1)
        s.until(lambda: s.app.console.state == "unknown")
        s.play("CTRL_O")
        s.play(lambda s: s.app.run_action("shell.restart"), "LEFT", "ENTER")
        self.assertTrue(s.app.console.front)
        self.runs_in(s, self.path("a"))

    def no_marks(self, s):
        """The shell gets nothing that makes its prompt say that it is there."""
        shell = s.app.console.shell
        shell.env, shell.start_file = lambda *a: {}, lambda token: None

    def test_a_silent_shell_is_known_before_a_command(self):
        s = self.screen()
        self.no_marks(s)
        s.play("CTRL_O")
        self.assertEqual(s.app.console.state, "soon")
        with mock.patch.object(_console, "START", 0.4):
            s.until(lambda: s.app.console.state == "mute")
        self.assertEqual(s.app.console.state, "mute")       # and it stays so

    @unittest.skipIf(WINDOWS, "a sh")
    def test_a_state_folder_with_an_odd_name(self):
        """A sh expands the value of ``ENV``: the path is not in it."""
        odd = self.path("st$(echo made>PWN)`echo made>PWN` $HOME 'x\" *")
        os.mkdir(odd)
        self.environ(CONUI_CONFIG=os.path.join(odd, "config.json"))
        s = self.screen()
        self.type(s, self.logger() + " one", "ENTER")
        self.assertEqual(self.logged(s, 1), [[self.path("a"), "one"]])
        self.rest(s)
        self.assertEqual([x for x in os.listdir(state.state_dir()) if x.startswith("shell-")], [])
        self.assertTrue(state.state_dir().startswith(odd))
        self.assertEqual([d for d, _s, files in os.walk(self.path()) if "PWN" in files], [])

    @unittest.skipIf(WINDOWS, "the start file of a sh")
    def test_the_start_file_of_a_shell_that_does_not_read_it(self):
        s = self.screen()
        shell = s.app.console.shell
        shell.env = lambda *a: {}
        shell.argv = lambda start=None: ["/bin/sh"]

        made, real = [], state.shell_file

        def make(script):
            made.append(real(script))
            self.assertTrue(os.path.exists(made[-1]))
            return made[-1]
        with mock.patch.object(state, "shell_file", make):
            with mock.patch.object(_console, "START", 0.4):
                s.app.command_line.set(self.logger())
                s.play("ENTER")
                s.until(lambda: s.app.console._line is None)
            self.assertEqual([os.path.exists(p) for p in made], [False])
            # and when nothing is sent to it
            s.app.console.end()
            with mock.patch.object(_console, "FILE", 0.2):
                s.play("CTRL_O")
            s.until(lambda: not os.path.exists(made[-1]))
        self.assertEqual(len(made), 2)
        self.assertTrue(s.app.console.running)

    def test_what_was_typed_after_a_command_that_is_not_sent(self):
        """Nobody knows what would read it: it is not sent, and that is said."""
        lost = text.t("shell.dropped")
        for keys, told in ((("a", "b", "c"), 1), ((("PASTE", "abc"),), 1), ((), 0)):
            with self.subTest(keys=keys):
                s = self.screen()
                self.no_marks(s)
                s.patient = False
                s.play("CTRL_O")
                s.until(lambda: s.app.console.running)
                sent = []
                s.app.command_line.set(self.logger())
                with mock.patch.object(_console, "START", 0.6):
                    s.app.console.run(self.logger(), s.left)
                    s.play(*keys)
                    self.assertEqual(len(s.app.console._line.keys), len(keys))
                    s.app.console.term.write = lambda data: sent.append(data) or True
                    s.until(lambda: s.app.console._line is None)
                self.assertEqual([t[0] for t in s.app._toasts].count(lost), told)
                self.assertEqual(sent, [])
                s.patient = True
                s.app.close()
        # and after a No to the question
        s = self.screen()
        self.type(s, "prompt $G" if WINDOWS else "PROMPT_COMMAND=", "ENTER")
        s.until(lambda: s.app.console.state == "unknown")
        console = s.app.console
        console._line = line = _console._Line(self.logger(), s.left, self.path("a"), None)
        line.keys += ["a", "b"]
        with mock.patch.object(console, "_sure", lambda: False):
            console._ask(line)
        self.assertIsNone(console._line)
        self.assertEqual([t[0] for t in s.app._toasts].count(lost), 1)

    def test_a_shell_that_says_nothing(self):
        s = self.screen()
        self.no_marks(s)
        with mock.patch.object(_console, "START", 0.4):
            s.app.command_line.set(self.logger())
            s.play("ENTER")
            s.until(lambda: s.app.console._line is None)
            s.play()
            self.said(s, "never says that it is ready")
            self.assertNotEqual(s.app.command_line.value, "")
            del s.app._toasts[:]
            s.play("CTRL_O", "ENTER")
            self.said(s, "never says that it is ready")
        self.assertEqual(self.logged(s, 0), [])

    def test_a_program_that_runs(self):
        s = self.screen()
        self.run_waiting(s)
        self.assertTrue(s.app.console.busy)
        s.play("CTRL_O")
        self.type(s, "echo more", "ENTER")
        self.assertEqual((s.app.command_line.value, s.app.console.front), ("echo more", False))
        if s.app.console.state == "busy" and s.app.overlay is None:
            self.said(s, "still runs")
        # leaving asks, and No is what Enter says
        s.play("F10", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("A program still runs"))
        if not WINDOWS:                     # known, however long it is silent
            with mock.patch.object(_console, "QUIET", 0):
                self.assertEqual(s.app.console.state, "busy")
        self.assertTrue(s.app.console.running)
        s.play("CTRL_O", "ENTER")
        self.see(s, "gone")
        self.rest(s)
        s.play("CTRL_O", "ENTER")
        self.see(s, "more")

    def test_control_c_and_control_d_at_the_prompt(self):
        s = self.screen()
        self.type(s, "echo hi", "ENTER")
        self.see(s, "hi")
        self.rest(s)
        self.type(s, "ab", "LEFT", "CTRL_C")
        self.type(s, "ab", "LEFT", "CTRL_D")
        self.rest(s)                            # until the shell has answered Ctrl+C
        s.play("CTRL_O")
        self.type(s, "echo more", "ENTER")
        self.see(s, "more")

    def longest(self, s, program, char):
        """``(line, argument)``: ``program`` with the longest word of
        ``char`` the shell can take."""
        console, path = s.app.console, self.path("a")
        n = next(n for n in range(console.shell.limit, 0, -1) if console.shell.sendable(
            " " + console.shell.cd(path, "%s %s" % (program, char * n), console._token + ".0000")[0]))
        return "%s %s" % (program, char * n), char * n

    def test_the_longest_line_arrives_whole(self):
        s = self.screen()
        s.play("CTRL_O", "CTRL_O")
        for i, char in enumerate(("x", "\u65e5", "\U0001f600")):
            line, argument = self.longest(s, self.logger(), char)
            for more, count in ((char, i), ("", i + 1)):
                # one character more is under the limit in characters, and refused
                with self.subTest(char=ascii(char), more=more):
                    ran = s.app.console.run(line + more, s.left)
                    self.assertEqual(ran, not more)
                    self.assertEqual(self.logged(s, count)[count:], [])
            self.assertEqual(self.logged(s, i + 1)[-1][1:], [argument])
            self.rest(s)
            s.play("CTRL_O")

    @unittest.skipIf(WINDOWS, "the terminal of a POSIX system keeps the line")
    def test_what_a_stand_in_reads_is_what_was_sent(self):
        script = self.path("reads.py")
        with open(script, "w", encoding="ascii") as f:
            f.write("import os, re, sys\nwith open(os.path.expandvars(os.environ['ENV'])) as f:\n"
                    "    token = re.search('133;A;([0-9a-f]+)', f.read()).group(1)\n"
                    "where = os.getcwd()\n"
                    "for _line in 'the cd', 'the command':\n"
                    "    print('\\x1b]133;A;%%s;%%s\\x1b\\\\' %% (token, where), end='', flush=True)\n"
                    "    line = sys.stdin.buffer.readline()\n"
                    "with open(%s, 'wb') as f:\n    f.write(line)\n"
                    "sys.stdin.buffer.readline()\n" % ascii(self.path("read.txt")))
        s = self.screen()
        shell = s.app.console.shell
        shell.program, shell.args, shell.name = sys.executable, (script,), "sh"
        s.play("CTRL_O", "CTRL_O")
        line, _argument = self.longest(s, "p", "\u65e5")
        self.assertLess(len(line) * 2, shell.limit)
        self.assertFalse(s.app.console.run(line + "\u65e5", s.left))
        self.assertTrue(s.app.console.run(line, s.left))
        s.until(lambda: os.path.exists(self.path("read.txt"))
                and os.path.getsize(self.path("read.txt")))
        with open(self.path("read.txt"), "rb") as f:
            self.assertEqual(f.read(), (" " + shell.here(line)[0] + "\n").encode("utf-8"))

    def test_leaving_with_yes(self):
        s = self.screen()
        self.run_waiting(s)
        ended = []
        quit_ = s.app.quit
        s.app.quit = lambda *a: ended.append(1) or quit_(*a)
        s.play("CTRL_O", "F10", "LEFT", "ENTER")
        self.assertEqual(ended, [1])

    def test_an_idle_shell_does_not_keep_connav(self):
        s = self.screen()
        self.type(s, "echo hi", "ENTER")
        self.see(s, "hi")
        self.rest(s)
        self.assertTrue(s.app.console.may_leave(s.app))

    def test_the_shell_ends(self):
        s = self.screen()
        self.type(s, "exit", "ENTER")
        s.until(lambda: s.app.console.term is None)
        self.assertIs(s.app.host, s.app.panels)
        self.assertEqual([w.key for w in s.app.desk.wins], ["panels"])
        self.type(s, "echo again", "ENTER")
        self.see(s, "again")

    def test_the_end_of_connav_leaves_no_shell(self):
        s = self.screen()
        self.run_waiting(s)
        term = s.app.console.term
        s.app.close()
        self.assertFalse(term.running)
        if not WINDOWS:
            self.assertRaises(OSError, os.kill, term.pid, 0)

    def test_where_the_shell_starts(self):
        home = os.path.expanduser("~")
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("x", b"x")
        eng = self.counting(self.loc("b"))                  # b is on a "server"
        runs = 0
        for location, folder in ((self.loc("a"), self.path("a")), (self.loc("b"), home),
                                 (core.loc_archive(self.loc("a", "z.zip"), "zip"), home)):
            s = self.screen(location, self.loc("a"))
            self.assertFalse(s.left.held)
            s.play("CTRL_O")
            self.type(s, self.logger(), "ENTER")
            runs += 1
            with self.subTest(location=location):
                self.assertEqual(self.logged(s, runs)[-1], [os.path.realpath(folder)])
        self.assertTrue(eng.listed)

    def test_a_shell_that_does_not_start(self):
        s = self.screen()
        s.app.console.shell.program = self.path("nosuch.exe")
        self.type(s, "echo x", "ENTER")
        self.assertEqual((s.app.command_line.value, s.app.console.term), ("echo x", None))
        self.said(s, "did not start")

    def test_the_shell_moves_no_panel(self):
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        self.type(s, "cd sub", "ENTER")
        self.type(s, "echo went", "ENTER")
        self.see(s, "went")
        s.play("CTRL_O")
        self.assertEqual(s.left.location, self.loc("a"))
        # and the next command is back in the folder of the panel
        s.app.command_line.set(self.logger())
        s.play("ENTER")
        self.assertEqual(self.logged(s, 1), [[os.path.realpath(self.path("a"))]])

    def test_the_history_survives_a_restart(self):
        s = self.screen()
        self.type(s, "echo one", "ENTER")
        self.see(s, "one")
        self.rest(s)
        s.play("CTRL_O")
        self.type(s, " echo secret", "ENTER")
        self.see(s, "secret")
        s.app.save_state()
        s = self.again()
        s.play("CTRL_E")
        self.assertEqual(s.app.command_line.value, "echo one")
        self.assertNotIn("secret", json.dumps(state.load(CommandHistory.STATE)))

    def test_a_line_that_is_too_long(self):
        s = self.screen()
        s.app.console.shell.limit = 100
        s.app.command_line.set("echo " + "x" * 200)
        s.play("ENTER")
        self.assertEqual(len(s.app.command_line.value), 205)
        self.said(s, "does not take this line")


class Way(ShellCase):
    """The way to the folder of a command, right before it is typed and right
    after the shell went there; and the keys that are typed meanwhile."""

    def setUp(self):
        super().setUp()
        for name in ("in", "far"):
            os.mkdir(self.path("a", name))

    def ready(self, *more):
        """A shell that waits in a/, the panel in a/in, and the lines that
        ConNAV types from now on."""
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        s.play("CTRL_O", lambda s: s.left.go(self.loc("a", "in", *more)))
        self.assertEqual(s.left.location, self.loc("a", "in", *more))
        lines, console = [], s.app.console
        write = console.term.write
        console.term.write = lambda data: lines.append(data) or write(data)
        return s, lines

    def swapped(self, target="far"):
        """a/in becomes a link to another folder of this machine."""
        support.patient(os.rename, self.path("a", "in"), self.path("a", "was"))
        if not self.link(self.path("a", target), os.path.join("a", "in"), True):
            self.skipTest("no symbolic links here")

    def refused(self, s, said):
        """The command did not run, its line has it again, and that is said."""
        console = s.app.console
        s.until(lambda: console._line is None)
        self.assertEqual(self.logged(s, 0), [])
        self.assertEqual(s.app.command_line.value, self.logger())
        self.assertIn(said, " ".join(t[0] for t in s.app._toasts))

    def test_two_lines_go_to_the_shell(self):
        """The ``cd`` alone, then the command without a path."""
        s, lines = self.ready()
        s.app.command_line.set(self.logger() + " x")
        s.play("ENTER")
        self.assertEqual(self.logged(s, 1), [[os.path.realpath(self.path("a", "in")), "x"]])
        self.rest(s)
        console = s.app.console
        shell, words = console.shell, [console._token + ".%04d" % n for n in (2, 3)]       # 1: is it too long?
        self.assertEqual(lines, [" %s\r" % shell.go(self.path("a", "in"), words[0])[0],
                                 " %s\r" % shell.here(self.logger() + " x", words[1])[0]])

    def test_a_link_that_was_made_while_the_shell_was_not_ready(self):
        """The way was looked at when Enter was pressed, and the shell came to
        its prompt later: nothing at all is typed."""
        eng = self.counting()
        s, lines = self.ready()
        s.app.command_line.set(self.logger())
        real, held = _console.Console._step, [True]
        with mock.patch.object(_console.Console, "_step",
                               lambda console: None if held else real(console)):
            s.patient = False
            s.play("ENTER")
            s.until(lambda: s.app.console._timer is not None)
            self.assertEqual(s.app.console._line.stage, "waits")
            self.swapped()
            eng.away.add(self.loc("a", "in"))
            held.clear()
            s.until(lambda: s.app.console._line is None)
        s.patient = True
        s.play()                        # the question about the link gets no answer
        self.refused(s, text.error("network-link")[:20])
        self.assertEqual(lines, [])
        self.assertFalse(s.app.console.front)
        self.assertTrue(s.left.held)

    def typing(self, s, stage, change):
        """``change()`` right before ConNAV types the line of ``stage``."""
        console = s.app.console
        real = console._type

        def type_(line, now, made):
            if now == stage:
                change()
            real(line, now, made)
        return mock.patch.object(console, "_type", type_)

    def test_a_disk_that_does_not_tell_its_folders_apart(self):
        """The text of the prompt alone is no proof: the user says it, once for a
        shell; without his yes the command is not sent."""
        s, lines = self.ready()
        real = ways.folder_at
        asks = text.t("shell.unproven.title")
        with mock.patch.object(ways, "folder_at", lambda *a: (real(*a)[0], None)):
            for no in ("ENTER", "ESCAPE"):
                del lines[:]
                s.app._toasts.clear()
                s.app.command_line.set(self.logger())
                s.play("ENTER", s.when(lambda: s.app.overlay is not None), s.shot, no)
                self.assertIsNotNone(s.shots[-1].find(asks), s.shots[-1].text())
                self.refused(s, "")
                self.assertEqual(len(lines), 1)         # the cd
                if s.app.console.front:
                    s.play("CTRL_O")
            s.play("ENTER", s.when(lambda: s.app.overlay is not None),
                   lambda _s: time.sleep(s.app.SETTLE + 0.05), "LEFT", "ENTER")
            self.logged(s, 1)
            self.rest(s)
            if s.app.console.front:
                s.play("CTRL_O")
            s.app.command_line.set(self.logger())
            s.play("ENTER")
            self.logged(s, 2)
            self.assertIsNone(s.app.overlay)
            self.rest(s)
            # another shell, another question
            s.app.console.end()
            s.app.command_line.set(self.logger())
            s.play("ENTER", s.when(lambda: s.app.overlay is not None), s.shot, "ESCAPE")
            self.assertIsNotNone(s.shots[-1].find(asks), s.shots[-1].text())
            self.assertEqual(len(self.logged(s, 2)), 2)

    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux tells where a shell is")
    def test_a_folder_that_was_another_one_during_the_cd(self):
        """Swapped before the ``cd`` and swapped back before the look after it:
        the shell is in the other one."""
        s, lines = self.ready()
        console = s.app.console
        real = console._came

        def back(line):
            self.assertEqual(os.path.realpath("/proc/%d/cwd" % console.term.pid),
                             os.path.realpath(self.path("a", "far")))
            os.unlink(self.path("a", "in"))
            os.rename(self.path("a", "was"), self.path("a", "in"))
            real(line)
        with self.typing(s, "goes", self.swapped), mock.patch.object(console, "_came", back):
            s.app.command_line.set(self.logger())
            s.play("ENTER")
        self.refused(s, text.t("shell.elsewhere", path="")[:40])
        self.assertEqual(len(lines), 1)

    def test_the_seat_of_a_shell(self):
        """What the system says of the folder a shell is in. It is asked about a
        place on a server only when the user chose one there."""
        seat, at, texts = self.loc("seat"), self.loc("a", "in"), []

        class Eng:
            code, number = None, 7

            def stat(self, location, follow=True, away=()):
                if location != seat:
                    return (None,) * 4 + (ways.DIR,) + (None,) * 7 + (1, 7, None)
                if self.code is not None and not away:
                    raise core.EngineError(self.code, 0, location, None, self.code)
                texts.append(away)
                return (None,) * 4 + (ways.DIR,) + (None,) * 7 + (1, self.number, None)

            def link_text(self, location, away=()):
                return "there"
        for code, number, away, want in (
                (None, 7, (), None), (None, 8, (), "elsewhere"), ("not-found", 7, (), "elsewhere"),
                ("permission", 7, ((at, "x"),), "elsewhere"), ("network-link", 7, (), "elsewhere"),
                ("network-link", 7, ((at, "x"),), None), ("network-link", 8, ((at, "x"),), "elsewhere")):
            with self.subTest(code, number=number, away=away), \
                    mock.patch.object(ways, "on_server", lambda *_a: False):
                eng = Eng()
                eng.code, eng.number = code, number
                del texts[:]
                self.assertEqual(ways.stands(eng, core, at, away, (1, 7), self.path("a", "in"),
                                             self.path("seat")), want)
                self.assertEqual([one for one in texts if one],
                                 [((seat, "there"),)] if code == "network-link" and away else [])
        for which, said, want in ((None, self.path("a", "in"), "unverified"),
                                  (None, self.path("a"), "elsewhere")):
            with mock.patch.object(ways, "folder_at", lambda *_a: (None, None)):
                self.assertEqual(ways.stands(Eng(), core, at, (), which, said), want)

    def test_a_link_that_was_made_between_the_look_and_the_cd(self):
        """The shell went through it, and said the same path as ever: the
        command is not typed."""
        s, lines = self.ready()
        with self.typing(s, "goes", self.swapped):
            s.app.command_line.set(self.logger())
            s.play("ENTER")
        self.refused(s, text.t("shell.elsewhere", path="")[:40])
        self.assertEqual(len(lines), 1)
        self.assertEqual(s.app._toasts[-1][1], "danger")
        # the next one is for the folder that is there now
        s.app._toasts.clear()
        s.play("CTRL_R")
        if s.app.console.front:
            s.play("CTRL_O")
        s.play("ENTER")
        self.assertEqual([os.path.realpath(row[0]) for row in self.logged(s, 1)],
                         [os.path.realpath(self.path("a", "far"))])

    def test_a_folder_that_went_away_before_the_cd(self):
        s, lines = self.ready()
        with self.typing(s, "goes", lambda: os.rmdir(self.path("a", "in"))):
            s.app.command_line.set(self.logger())
            s.play("ENTER")
        self.refused(s, text.t("shell.elsewhere", path="")[:40])
        self.assertEqual(len(lines), 1)

    def test_a_shell_that_stands_somewhere_else(self):
        """Its prompt names another folder, or none."""
        s, lines = self.ready()
        for said in (self.path("a"), self.path("a", "far"), None):
            with self.subTest(said):
                del lines[:]
                s.app._toasts.clear()
                console = s.app.console
                real = console._came

                def came(line, said=said, real=real):
                    s.app.console.prompt.said = said
                    real(line)
                with mock.patch.object(console, "_came", came):
                    s.app.command_line.set(self.logger())
                    s.play("ENTER")
                self.refused(s, text.t("shell.elsewhere", path="")[:40])
                self.assertEqual(len(lines), 1)
                if console.front:
                    s.play("CTRL_O")

    def test_an_answer_nobody_knows_is_a_no(self):
        """Of the look before the ``cd``, and of the one after it."""
        s, lines = self.ready()
        for name, answer, typed in (("folder_at", ("never-seen", None), 0), ("stands", "never-seen", 1)):
            with self.subTest(name), mock.patch.object(ways, name, lambda *a, answer=answer: answer):
                del lines[:]
                s.app._toasts.clear()
                s.app.command_line.set(self.logger())
                # ``reach`` goes by the first of them, too
                with mock.patch.object(ways, "reach", lambda *a: None):
                    s.play("ENTER")
                self.refused(s, text.error("never-seen")[:10])
                self.assertEqual(len(lines), typed)
                self.assertFalse(s.app.console.front)

    def test_a_look_that_fails_leaves_no_line_behind(self):
        s, lines = self.ready()

        def bad(*_args):
            raise ValueError("odd")
        for name in ("folder_at", "stands"):
            with self.subTest(name), mock.patch.object(ways, "reach", lambda *a: None), \
                    mock.patch.object(ways, name, bad):
                s.app.command_line.set(self.logger())
                s.play("ENTER")
                self.refused(s, "odd")
                if s.app.console.front:
                    s.play("CTRL_O")

    def test_where_a_shell_stands(self):
        """The text of the prompt and the folder itself."""
        eng, at, path = self.counting(), self.loc("a", "in"), self.path("a", "in")
        code, which = ways.folder_at(eng, core, at, ())
        self.assertIsNone(code)
        self.assertIsNotNone(which)

        def stands(said, which=which, at=at):
            return ways.stands(eng, core, at, (), which, said)
        self.assertIsNone(stands(path))
        self.assertEqual(stands(path, (1, 2)), "elsewhere")
        for said in (None, "", self.path("a"), self.path("a", "far"), self.path("a", "none"), path + "x"):
            with self.subTest(said):
                self.assertEqual(stands(said), "elsewhere")
        if WINDOWS:
            self.assertIsNone(stands(path.upper()))
            del eng.looked[:]
            other = "Q" if path[0].upper() != "Q" else "R"
            for said in (other + path[1:], "\\\\.\\connav-none\\x", "\\" + path[3:]):
                self.assertEqual(stands(said), "elsewhere")
            self.assertEqual({at for at, _follow in eng.looked}, {at})     # and nobody else was asked
        else:
            for name in ("n\nl", "\x85x", "u\u2028v", "\udcff"):
                os.mkdir(self.path("a", name))
                there = self.loc("a", name)
                number = ways.folder_at(eng, core, there, ())[1]
                cleaned = self.path("a", name.replace("\n", "?").replace("\x85", "?").replace("\u2028", "?"))
                for said in (self.path("a", name), cleaned):
                    self.assertIsNone(stands(said, number, there), ascii(said))
        # a shell that writes the path without the links in it
        if self.link(self.path("a", "in"), os.path.join("a", "way"), True):
            self.assertIsNone(stands(path, which, self.loc("a", "way")))
            self.assertIsNone(stands(self.path("a", "way"), which, self.loc("a", "way")))
        eng.away.add(at)
        self.assertEqual(stands(path), "network-link")

    # ---- keys --------------------------------------------------------------------------
    KEYS = ("e", "x", "F8", ("PASTE", "y"), "DELETE", "CTRL_A")

    def panels_are_still(self, s):
        """No key got to a panel or to its line."""
        self.assertIsNone(s.app.overlay)
        self.assertEqual((s.marked(s.left), s.app.board.running()), ([], []))

    def test_keys_that_come_while_the_folder_is_looked_at(self):
        """No shell runs yet: they are for the one that starts."""
        eng = self.counting()
        s = self.screen()
        got = self.path("a", "typed.txt")
        eng.gate.clear()
        s.patient = False
        s.play(*(tuple("echo first") + ("ENTER",)))
        self.assertTrue(s.app.console.front)
        self.assertFalse(s.app.console.running)
        self.assertIsNotNone(s.frames[-1].find(text.t("shell.comes")[:12]))
        s.play(*"echo typed> typed.txt", "ENTER", "F8")
        self.assertEqual(s.app.command_line.value, "")
        self.panels_are_still(s)
        self.assertEqual(s.app.console._line.keys[-3:], ["t", "ENTER", "F8"])
        eng.gate.set()
        s.patient = True
        s.until(lambda: os.path.exists(got) and os.path.getsize(got))
        with open(got) as f:
            self.assertEqual(f.read().strip(), "typed")

    def test_keys_for_a_shell_that_does_not_come(self):
        """The way leads away by now: they are dropped, and that is said."""
        eng = self.counting()
        for how in ("ENTER", "CTRL_O"):
            with self.subTest(how):
                s = self.screen()
                s.play(lambda s: s.left.go(self.loc("a", "in")))
                eng.gate.clear()
                s.patient = False
                if how == "ENTER":
                    s.app.command_line.set("echo x")
                s.play(how, *self.KEYS)
                self.assertTrue(s.app.console.front)
                self.panels_are_still(s)
                if how == "ENTER":
                    eng.away.add(self.loc("a", "in"))
                    eng.gate.set()
                    s.until(lambda: s.app.console._line is None)
                    s.play("ESCAPE")            # the question about the link
                    eng.away.clear()
                else:
                    with mock.patch.object(_console, "ShellTerminal" if WINDOWS else "LocalTerminal",
                                           side_effect=OSError("none")):
                        eng.gate.set()
                        s.until(lambda: s.app.console._starts is None)
                s.patient = True
                s.play()
                self.panels_are_still(s)
                self.assertIsNone(s.app.console.window)
                self.assertFalse(s.app.console.front)
                self.assertEqual(s.app.console._held, [])
                self.assertIn(text.t("shell.dropped" if how == "ENTER" else "shell.dropped.start"),
                              [t[0] for t in s.app._toasts])

    def test_control_o_and_what_is_typed_behind_it(self):
        eng = self.counting()
        s = self.screen()
        got = self.path("a", "typed.txt")
        eng.gate.clear()
        s.patient = False
        s.play("CTRL_O", *"echo typed> typed.txt", "ENTER")
        self.assertEqual((s.app.console.front, s.app.console.running), (True, False))
        self.assertEqual(s.app.command_line.value, "")
        eng.gate.set()
        s.patient = True
        s.until(lambda: os.path.exists(got) and os.path.getsize(got))
        self.assertTrue(s.app.console.front)

    def test_who_goes_back_to_the_panels_stays_there(self):
        """Ctrl+O twice while the shell starts: it does not come to the front
        when it is there."""
        eng = self.counting()
        s = self.screen()
        eng.gate.clear()
        s.patient = False
        s.play("CTRL_O", "x", "CTRL_O")
        self.assertFalse(s.app.console.front)
        s.play("y")
        self.assertEqual(s.app.command_line.value, "y")
        eng.gate.set()
        s.until(lambda: s.app.console.running)
        s.patient = True
        s.play()
        self.assertFalse(s.app.console.front)
        s.app.command_line.set("")
        s.play("CTRL_O")
        self.assertTrue(s.app.console.front)

    def test_a_window_with_a_shell_has_its_keys_from_the_start(self):
        eng = self.counting()
        s = self.screen(desk=True)
        got = self.path("a", "typed.txt")

        def sessions():
            return [w.child for w in s.app.desk.wins if hasattr(w.child, "runner")]
        s.play(lambda s: s.left.go(self.loc("a")))
        eng.gate.clear()
        s.patient = False
        s.play(lambda s: deskmode.open_session(s.app, s.left), *"echo typed> typed.txt", "ENTER", "F8")
        self.panels_are_still(s)
        self.assertEqual([win.waits for win in sessions()], [True])
        self.assertNotIn(text.t("session.over"), sessions()[0].title_text())
        eng.gate.set()
        s.patient = True
        s.until(lambda: os.path.exists(got) and os.path.getsize(got))
        self.assertEqual([win.waits for win in sessions()], [False])
        sessions()[0].runner.end()
        # one that does not start, and one the user closes before it did
        for closes in (False, True):
            with self.subTest(closes=closes):
                for win in sessions():
                    s.app.desk_mode.remove(win)
                eng.gate.clear()
                s.patient = False
                s.app._toasts.clear()
                s.play(lambda s: deskmode.open_session(s.app, s.left), "x", "F8")
                self.panels_are_still(s)
                if closes:
                    s.play(lambda s: sessions()[0].close())
                with mock.patch.object(_console, "ShellTerminal" if WINDOWS else "LocalTerminal",
                                       side_effect=OSError("none")) as made:
                    eng.gate.set()
                    s.patient = True
                    s.until(lambda: eng.gate.is_set() and not sessions())
                    s.play()
                self.assertEqual(bool(made.call_args_list), not closes)
                self.assertEqual(text.t("shell.dropped.start") in [t[0] for t in s.app._toasts], not closes)


@unittest.skipUnless(WINDOWS, "cmd")
class Cmd(ShellCase):
    """What only cmd does."""

    #: A name, and whether it arrives whole as ``%~f1`` too.
    NAMES = ("%", "%%", "50%", "50%.txt", "a%20b.txt", "%A% y", "%A%", "x %A%", "a&b%c&d", "%~1", "%1",
             "100% of (it).txt", "a %A% b%", "%&echo x&b.txt", "%&md PWN&b", "x%&md PWN&%")

    def test_a_percent_sign_in_a_name(self):
        """The name arrives whole in a batch file, however that writes it,
        and in a program; no part of it runs."""
        see, log = self.path("see.py"), self.path("log.txt")
        with open(see, "w", encoding="ascii") as f:
            f.write("import sys\nwith open(sys.argv[1], 'a') as f:\n"
                    "    f.write(ascii(sys.argv[2:]) + '\\n')\n")
        program = '"%s" "%s" "%s"' % (sys.executable, see, log)
        batch, there = self.path("use.bat"), self.path("names")
        os.mkdir(there)
        with open(batch, "w", encoding="ascii", newline="") as f:
            f.write("\r\n".join((
                "@echo off", program + ' A "%~1"', program + " B %1", program + " C %*",
                'if exist "%~1" ' + program + " D", "if exist %1 " + program + " E",
                'set "V=%~1"', program + ' F "%V%"', "")))
        lines = []
        for name in self.NAMES:
            word = CMD.word(name)
            self.assertEqual((word[0], word[-1]), ('"', '"'))
            with open(os.path.join(there, name), "w"):
                pass
            # typed, not in a batch file: that is how ConNAV gives it to cmd
            lines += ['"%s" %s' % (batch, word), "%s Z %s" % (program, word)]
        said = "\r\n".join(lines + ["exit", ""])
        want = [list(row) for name in self.NAMES for row in (
            ("A", name), ("B", name), ("C", name), ("D",), ("E",), ("F", name), ("Z", name))]
        for value in (None, "SET&VAL"):
            with self.subTest(value=value):
                with open(log, "w"):
                    pass
                self.environ(A=value)
                subprocess.run([shells.here().program, "/d", "/e:on", "/v:off", "/k"], cwd=there,
                               input=said.encode("ascii"), stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=120)
                with open(log, encoding="ascii") as f:
                    got = [ast.literal_eval(line) for line in f]
                self.assertEqual(got, want)
                self.assertEqual(sorted(os.listdir(there)), sorted(self.NAMES))

    def test_a_program_is_none_the_better_for_another_size(self):
        """It waits for a line, and its last row looks like the prompt."""
        with open(self.path("a", "ask.bat"), "w", encoding="ascii", newline="") as f:
            f.write("set /p x=%CD%^>\r\n")
        with open(self.path("ask.py"), "w", encoding="ascii") as f:
            f.write("print('what now', flush=True)\ninput()\n")
        for name, look, said in (
                ("batch", None, ".\\ask.bat"), ("cmd", None, '"%s" /d /k prompt $P$G' % shells.here().program),
                ("program", "$P$_", "%s %s" % (self.python, shells.here().word(self.path("ask.py"))))):
            with self.subTest(name):
                self.environ(PROMPT=look)
                s = self.screen()
                s.play("CTRL_O")
                console = s.app.console
                s.until(lambda: console.state == "idle")
                self.type(s, said, "ENTER")
                s.until(lambda: console.state == "unknown")
                for size in ((60, 9), (77, 13), (50, 20)):
                    pieces = console.prompt._pieces
                    console.term.resize(*size)
                    s.until(lambda: console.prompt._pieces > pieces)
                    s.until(lambda: console.state != "busy")
                    self.assertEqual(console.state, "unknown")
                self.assertFalse(self.tries(s))

    def reader(self, passes):
        """``for`` over a program that reads a line and writes it down."""
        script, got = self.path("reader.py"), self.path("got.txt")
        with open(script, "w", encoding="ascii") as f:
            f.write("line = input()\nwith open(%s, 'a') as f:\n    f.write(ascii(line) + '\\n')\n"
                    % ascii(got))
        return "for /l %%i in (1,1,%d) do %s %s" % (passes, self.python, shells.here().word(script)), got

    @staticmethod
    def lines(path):
        try:
            with open(path, encoding="ascii") as f:
                return f.read().split("\n")[:-1]
        except OSError:
            return []

    def loop(self, s, typed, passes):
        """Run a ``for`` whose passes read a line; try to run something from
        the panel all the time. Returns what the passes read."""
        line, got = self.reader(passes)
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        s.patient = False
        if typed:
            s.play(("PASTE", line), "ENTER")
        else:
            s.app.console.run(line, s.left)     # goes when the folder was looked at
            s.until(lambda: s.app.console._line is None or s.app.console._line.sent)
        for n in range(passes):
            end = time.monotonic() + 0.05
            while time.monotonic() < end:
                self.assertFalse(self.tries(s), n)
            s.app.console.term.view.sink("ENTER")
            before = time.monotonic() + support.LIMIT
            while len(self.lines(got)) <= n:
                self.assertFalse(self.tries(s), n)
                self.assertLess(time.monotonic(), before)
        s.patient = True
        return self.lines(got)

    def test_a_stall_between_the_prompt_and_the_command(self):
        """In a ``for`` cmd writes its prompt and then the command. ConNAV is
        held up right between the two."""
        for typed in (False, True):
            for hold in (0.25, 1.0):
                with self.subTest(typed=typed, hold=hold):
                    s = self.screen()
                    s.play("CTRL_O", "CTRL_O")
                    s.until(lambda: s.app.console.state == "idle")
                    prompt, held = s.app.console.prompt, []
                    feed = prompt.feed

                    def slow(data, show):
                        data = bytes(data)
                        at = data.rfind(b"\x1b]133;B;")
                        if at < 0 or len(held) == 3:
                            return feed(data, show)
                        held.append(1)
                        at = data.index(b"\\" if b"\x1b\\" in data[at:] else b"\x07", at) + 1
                        feed(data[:at], show)
                        self.assertNotEqual(prompt.look(), "idle")
                        time.sleep(hold)                # the loop of the app stands still
                        self.assertNotEqual(prompt.look(), "idle")
                        return feed(data[at:], show) if data[at:] else None
                    with mock.patch.object(prompt, "feed", slow):
                        got = self.loop(s, typed, 4)
                    self.assertEqual(got, ["''"] * 4)
                    self.assertEqual(len(held), 3)
                    os.unlink(self.path("got.txt"))
                    s.app.close()

    #: Of ``test_all_processors_busy``.
    RUNS, PASSES = 1, 12

    def test_all_processors_busy(self):
        burn = "import time\nend = time.monotonic() + %d\nwhile time.monotonic() < end: pass" % (
            60 * self.RUNS)
        load = [subprocess.Popen([sys.executable, "-c", burn]) for _n in range(os.cpu_count() + 2)]
        try:
            for run in range(self.RUNS):
                with self.subTest(run=run):
                    s = self.screen()
                    self.assertEqual(self.loop(s, run % 2 == 1, self.PASSES), ["''"] * self.PASSES)
                    os.unlink(self.path("got.txt"))
                    s.app.close()
        finally:
            for one in load:
                one.kill()
                one.wait()

    def test_the_end_of_a_line_of_connav(self):
        """Its title comes, and with it the state is known at once."""
        s = self.screen()
        for line in ("echo hi", "nosuchprogram", "cd nosuch", "dir | sort", "echo a & echo b",
                     "echo a || echo b", "if a==b echo x", "for %i in (1 2) do @echo %i", "echo :)",
                     'echo "a & b"', "echo a>out.txt", "set CONNAVY=x", "type nul"):
            with self.subTest(line=line):
                # as from the panel: a plain settled prompt would not do
                with mock.patch.object(_prompt, "SLOW", 60), mock.patch.object(_prompt, "QUIET", 60):
                    self.assertTrue(s.app.console.run(line, s.left))
                    s.until(lambda: s.app.console._line is None and s.app.console.state == "idle")
                s.play("CTRL_O")
        s.app.console.run("echo %CONNAVY%.%ERRORLEVEL%", s.left)
        self.see(s, "x.0")
        self.rest(s)
        s.play("CTRL_O")
        for line, said in (("cmd /c exit 7", "7"), ("nosuchprogram", "9009"), ("cd nosuch", "1")):
            with self.subTest(line=line):
                s.app.console.run(line, s.left)
                self.rest(s)
                # typed by the user: ``&&`` in the next line of ConNAV would change it
                s.play(("PASTE", "echo [%ERRORLEVEL%]"), "ENTER")
                self.see(s, "[%s]" % said)
                self.rest(s)
                s.play("CTRL_O")

    def test_a_line_that_does_not_say_its_end(self):
        s = self.screen()
        s.app.console.run("rem x", s.left)
        self.asks(s, True)
        self.see(s, "NEXT")
        self.rest(s)
        self.assertTrue(self.tries(s))

    def test_a_question_for_a_command_on_its_way(self):
        """The command waits for the prompt to settle when a program in the
        background prints: that is asked, and the command is not dropped."""
        script = self.path("back.py")
        with open(script, "w", encoding="ascii") as f:
            f.write("import time\ntime.sleep(0.6)\nprint('ba' + 'ck', flush=True)\n")
        for answer in (("ENTER",), ("LEFT", "ENTER")):
            with self.subTest(answer=answer):
                s = self.screen()
                s.play("CTRL_O")
                s.until(lambda: s.app.console.state == "idle")
                with mock.patch.object(_prompt, "SLOW", 60):
                    s.patient = False
                    s.play(("PASTE", "start /b %s %s" % (self.python, shells.here().word(script))),
                           "ENTER")
                    s.until(lambda: s.app.console.state == "soon")
                    failed = []
                    self.assertTrue(s.app.console.run("echo NEXT", s.left, lambda: failed.append(1)))
                    self.assertIsNotNone(s.app.console._line)
                    s.play(s.when(lambda: s.app.overlay is not None), s.shot, *answer)
                    s.patient = True
                    self.assertIsNotNone(s.shots[-1].find("The shell is silent"))
                    self.assertIsNone(s.app.overlay)
                if answer[1:]:
                    self.see(s, "NEXT")
                    self.rest(s)
                self.assertEqual(failed, [1] * (2 - len(answer)))
                s.app.close()

    def test_a_loop_the_user_typed(self):
        """Nothing is known after it until a line of ConNAV's own ended."""
        s = self.screen()
        s.play("CTRL_O")
        self.type(s, "for %i in (1 2) do @echo o%i", "ENTER")
        self.see(s, "o2")
        self.asks(s, False)
        self.asks(s, True)
        self.see(s, "NEXT")
        self.rest(s)
        self.assertTrue(self.tries(s))


@unittest.skipIf(WINDOWS or not os.path.exists("/bin/bash"), "bash")
class ShellBash(Shell):
    """bash, whose prompt says where it is."""

    SHELL = "/bin/bash"

    def test_the_marks(self):
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.state == "idle")
        self.assertEqual(s.app.console.term.view.source.vt.cwd, os.path.realpath(self.path("a")))

    def test_no_program_gets_the_word_of_the_mark(self):
        s = self.screen()
        self.type(s, "env > env.txt; cat /proc/$$/environ > first.txt", "ENTER")
        self.rest(s)
        for name in ("env.txt", "first.txt"):
            with open(self.path("a", name)) as f:
                said = f.read()
            self.assertNotIn("133;", said)
            self.assertNotIn(s.app.console._token, said)
            self.assertNotIn("PROMPT_COMMAND", said)
        # and the file that had it is gone
        self.assertEqual([n for n in os.listdir(state.state_dir()) if n.startswith("shell-")], [])

    #: A line that takes the next one as its input, and what answers it.
    READS = ("read x; echo GOT=$x", "select x in a b; do echo GOT=$x; break; done",
             "while read x; do echo GOT=$x; break; done", "read -r x && echo GOT=$x")

    def test_a_read_that_was_typed_ahead(self):
        for first in ("sleep 0.6", ""):
            for line in self.READS:
                with self.subTest(first=first, line=line):
                    s = self.screen()
                    s.play("CTRL_O")
                    s.until(lambda: s.app.console.state == "idle")
                    s.patient = False
                    if first:
                        self.type(s, first, "ENTER")
                    self.type(s, line, "ENTER")
                    end = time.monotonic() + 1.0 + _prompt.QUIET
                    while time.monotonic() < end:
                        self.assertFalse(self.tries(s))
                    s.patient = True
                    self.asks(s, False)
                    s.play("1", "ENTER")
                    self.see(s, "GOT=" + ("a" if "select" in line else "1"))
                    # the program took an Enter: only the user knows now
                    self.asks(s, True)
                    self.see(s, "NEXT")
                    self.rest(s)
                    self.assertTrue(self.tries(s))
                    s.app.close()

    #: The terminal stays with the shell for the time this takes.
    SLOW = "for ((i=0;i<300000;i++)); do :; done"

    def test_each_line_brings_a_prompt(self):
        """Lines sent in one go, by every kind of Enter."""
        s = self.screen()
        self.type(s, "bind 'set enable-bracketed-paste off'", "ENTER")
        self.rest(s)
        prompt = s.app.console.prompt
        for keys, lines in (
                (tuple(self.SLOW) + ("ENTER",) + tuple("echo b") + ("ENTER",), 2),
                ((("PASTE", self.SLOW + "\necho b\necho c\n"),), 3),
                ((("PASTE", self.SLOW + "\recho b\recho c\r"),), 3),
                ((("PASTE", self.SLOW + "\r\necho b\r\necho c"), "ENTER"), 3),
                (tuple(self.SLOW) + ("CTRL_J",) + tuple("echo b") + ("CTRL_J",), 2)):
            with self.subTest(keys=str(keys)[:60]):
                s.until(lambda: s.app.console.state == "idle")
                before = prompt.count
                s.patient = False
                seen = []

                def look(_s=None):
                    seen.append((s.app.console.state, prompt.count))
                    return seen[-1][0] == "idle"
                s.play(*keys + (look,))
                s.until(look)
                self.assertEqual({n for state, n in seen if state == "idle"}, {before + lines})
                s.patient = True

    def test_an_enter_for_a_program_of_connavs_line(self):
        """No question after the most common case: the user answered a
        program that was started from the panel."""
        s = self.screen()
        self.run_waiting(s)
        s.play("ENTER")
        self.see(s, "gone")
        s.until(lambda: s.app.console.state == "idle")
        self.assertTrue(self.tries(s))

    def files(self, bashrc):
        with open(self.path("home", ".bashrc"), "w") as f:
            f.write(bashrc)

    def test_the_start_file_of_the_user(self):
        """What it sets stays, and the prompt still says that it is there,
        after all the user has there. No program gets anything of that."""
        self.environ(WAS=os.pathsep.join(p for p in os.environ["PATH"].split(":") if p[:1] == "/"))
        for bashrc, said in (
                ("PROMPT_COMMAND=own\nown() { OWN=ran; }\n", "ran:ignorespace"),
                ("PROMPT_COMMAND=(own two)\nown() { OWN=ran; }\ntwo() { OWN=$OWN.two; }\n",
                 "ran.two:ignorespace"),
                ("HISTCONTROL=ignoredups\nOWN=x\n", "x:ignoredups:ignorespace"),
                ("HISTCONTROL=ignoreboth\nOWN=x\n", "x:ignoreboth"),
                ("export PROMPT_COMMAND='OWN=ran'\n", "ran:ignorespace"),
                ("PROMPT_COMMAND='OWN=ran;'\n", "ran:ignorespace"),
                ("PROMPT_COMMAND='OWN=ran # x'\n", "ran:ignorespace"),
                ("alias printf=false local=false unset=false builtin=false export=false declare=false\n"
                 "OWN=x\n", "x:ignorespace"),
                ("OWN=x\nreturn 0\nOWN=y\n", "x:ignorespace"), ("set -u\nOWN=x\n", "x:ignorespace"),
                ("OWN=x\nfalse\n", "x:ignorespace"), ("OWN=x\nset -a\n", "x:ignorespace")):
            if "two" in bashrc and not self.arrays():
                said = "ran:ignorespace"            # an older bash runs the first one only
            with self.subTest(bashrc=bashrc):
                self.files(bashrc)
                s = self.screen()
                self.type(s, "echo $OWN:$HISTCONTROL; env | grep -ci 'connav_prompt\\|PROMPT_COMMAND'; "
                          'P=("${PROMPT_COMMAND[@]}"); '
                          '[[ $PATH == "$WAS" && ${P[${#P[@]}-1]} == *__connav_prompt ]] && '
                          "echo as it was", "ENTER")
                self.see(s, said)
                self.see(s, "0")
                self.see(s, "as it was")
                self.rest(s)
                s.app.close()

    @staticmethod
    def arrays():
        return subprocess.run(["/bin/bash", "-c", "((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 501))"],
                              timeout=20).returncode == 0

    def test_a_path_of_the_users_start_file(self):
        self.files("PATH=.:$PATH::rel:~/bin:\n")
        s = self.screen()
        self.type(s, "echo $PATH > path.txt", "ENTER")
        self.rest(s)
        with open(self.path("a", "path.txt")) as f:
            parts = f.read().rstrip("\n").split(":")
        self.assertEqual([p for p in parts if not p.startswith("/")], [])
        self.assertEqual(parts[-1], self.path("home", "bin"))
        self.assertIn("/bin", " ".join(parts))

    def test_a_program_below_the_home_folder(self):
        """bash looks for "~/bin" in ``PATH`` below the home folder; a program
        that looks itself takes it for a folder "~" where it stands."""
        for place, said in ((("a", "~", "bin"), "HERE"), (("home", "bin"), "HOME")):
            os.makedirs(self.path(*place))
            self.file(os.path.join(*place, "prog"), data=("#!/bin/sh\necho %s\n" % said).encode())
            os.chmod(self.path(*place, "prog"), 0o755)
        self.files("PATH='~/bin:/usr/bin:/bin:~/a b'\n")
        s = self.screen()
        self.type(s, "env prog > got.txt; prog >> got.txt; echo $PATH > path.txt", "ENTER")
        self.rest(s)
        with open(self.path("a", "got.txt")) as f:
            self.assertEqual(f.read(), "HOME\nHOME\n")
        with open(self.path("a", "path.txt")) as f:
            self.assertEqual(f.read(), "%s:/usr/bin:/bin:%s\n" % (
                self.path("home", "bin"), self.path("home", "a b")))
        s.app.close()
        # without a home folder that is a full path there is none
        for home in ("", "HOME=rel\n", "HOME=/x:y\n"):
            self.files((home or "unset HOME\n") + "PATH='~/bin:/usr/bin:/bin'\n")
            s = self.screen()
            self.type(s, "echo $PATH > path.txt; env prog > got.txt", "ENTER")
            self.rest(s)
            with self.subTest(home=home):
                with open(self.path("a", "path.txt")) as f:
                    self.assertEqual(f.read(), "/usr/bin:/bin\n")
                with open(self.path("a", "got.txt")) as f:
                    self.assertEqual(f.read(), "")
            s.app.close()

    def test_a_start_file_that_ends_the_shell_or_becomes_another(self):
        self.files("exec /bin/cat\n")
        s = self.screen()
        with mock.patch.object(_console, "START", 0.6):
            s.app.command_line.set("echo x")
            s.play("ENTER")
            s.until(lambda: s.app.console._line is None)
            s.play()
            self.said(s, "never says that it is ready")
        self.assertNotIn("echo x", "\n".join(self.rows(s)[2:-2]))
        s.app.close()
        self.files("exit 0\n")
        s = self.screen()
        s.play("CTRL_O")
        s.until(lambda: s.app.console.term is None)
        self.assertEqual([n for n in os.listdir(state.state_dir()) if n.startswith("shell-")], [])

    def test_a_state_folder_that_cannot_be_used(self):
        s = self.screen()
        with mock.patch.object(state, "shell_file", side_effect=state.StateError("no room")):
            s.play("CTRL_O")
        self.said(s, "No start file, no commands for the shell: no room")
        self.see(s, self.rows(s)[-3].strip())
        self.assertFalse(self.tries(s))

    def test_what_connav_sends_is_not_in_the_history_of_the_shell(self):
        s = self.screen()
        self.type(s, "echo by-connav", "ENTER")
        self.rest(s)
        self.type(s, "echo by-user", "ENTER")
        self.rest(s)
        self.type(s, "exit", "ENTER")
        s.until(lambda: s.app.console.term is None)
        with open(self.path("home", "history")) as f:
            self.assertEqual(f.read().split("\n"), ["echo by-user", "exit", ""])


@unittest.skipIf(WINDOWS or not os.path.exists("/bin/bash"), "bash")
class ShellVi(ShellCase):
    """bash with the keys of vi."""

    SHELL = "/bin/bash"
    begun = Shell.begun
    runs_in = Shell.runs_in
    test_a_line_that_was_begun_is_taken_away = Shell.test_a_line_that_was_begun_is_taken_away

    def setUp(self):
        super().setUp()
        with open(self.path("home", ".bashrc"), "w") as f:
            f.write("set -o vi\n")


@unittest.skipIf(WINDOWS, "a POSIX shell")
class ShellPlain(Shell):
    """/bin/sh, when that is bash."""

    SHELL = "/bin/sh"

    def test_the_file_the_user_named(self):
        """``ENV`` of the user is read, and is what the shell passes on."""
        own = self.path("home", "own env.sh")
        with open(own, "w") as f:
            f.write("OWN=read\n")
        for value, said in ((own, "read:%s:" % own), ("$HOME/own env.sh", "read:$HOME/own env.sh:"),
                            (self.path("nosuch"), ":%s:" % self.path("nosuch")), (None, "::")):
            with self.subTest(value=value):
                self.environ(ENV=value)
                s = self.screen()
                self.type(s, 'echo "$OWN:$ENV:$CONNAV_ENV$CONNAV_START$__connav_file" > said.txt', "ENTER")
                self.rest(s)
                with open(self.path("a", "said.txt")) as f:
                    self.assertEqual(f.read(), said + "\n")
                s.app.close()


# ---------------------------------------------------------------------------
# the user menu
# ---------------------------------------------------------------------------

class Traps(ShellCase):
    """A name that is a command in itself, and lines in which it would be
    read as one."""

    #: (shell, name, what stands before it, what stands after it)
    TRAPS = [(SH, "$(touch HIT)", before, after) for before, after in (
        ('echo "$(basename "', '")"'), ('echo "${x:-"', '"}"'), ('echo "`echo "', '"`"'),
        ('echo "$((1+$(echo "', '")))"'), ('echo $"', '"'), ("echo ${x:-$'\\''", "'}"),
        ("cat <<EOF ", "\nEOF"), ("echo $[", "]"), ("echo $((", "))"), ("eval echo ", ""),
        ("sh -c ", ""), ("env X=1 sh -c ", ""), ("x=1 command eval ", ""),
        ("find . -prune -exec sh -c ", " \\;"), ("echo x | xargs sh -c ", ""),
        ("X=env; $X -u A sh -c ", ""), ("X='env -u'; $X A sh -c ", ""), ("X=env; $X a.b=1 sh -c ", ""),
        ("env a.b=1 sh -c ", ""), ("env -- a.b=1 sh -c ", ""), ("S=/bin/sh; echo x | xargs $S -c ", ""),
        ("S=/bin/sh; find . -prune -exec $S -c ", " \\;"), ("X=env; $X BASH_ENV=", " bash -c :"),
        ("echo x | xargs env BASH_ENV=", " bash -c :"),
        ("echo x >&", ""), ("echo x >& ", ""), ("echo x 1>& log/", ""), ("{ echo x; } >& ", ""),
        ("echo x | cat >& ", ""), ("setsid -w /bin/s[h] -c ", ""), ("find . -prune -exec /bin/s[h] -c ", " \\;"))]
    TRAPS += [(CMD, "a&copy nul HIT&x", before, after) for before, after in (
        ("echo %QUOTE% ", ""), ("echo %QUOTE:x=y z% ", ""), ("copy %QUOTE%", ""),
        ("echo %QUOTE:b= ", "%"), ('cmd /c "prog" ', ""), ('c^md.exe /s/c "prog" ', ""),
        ('cmd/d /s /c"prog" ', ""), ('start "" /b /wait cmd /c "prog" ', ""),
        ('echo x | cmd /c "prog" ', ""),
        ('cmd /v:off /r "echo" ', ' "x"'), ('call cmd /c "prog" ', ""),
        ('start /b /wait cmd /c "prog" ', ""))]

    def setUp(self):
        super().setUp()
        self.environ(QUOTE='a"b')

    def ran(self, shell, lines):
        """Give ``lines`` to a shell of that kind when this system has one.
        Was one of the names run?"""
        for line in lines:
            if shell is CMD and WINDOWS:
                argv, said = [CMD.program, "/q", "/d"] + list(CMD.args), line + "\nexit\n"
            elif shell is SH and not WINDOWS:
                argv, said = ["/bin/sh"], line + "\n"
            else:
                continue
            subprocess.run(argv, input=said.encode("utf-8"), cwd=self.path("a"), timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return os.path.exists(self.path("a", "HIT"))

    def traps(self):
        """One screen for each shell, its panel on the name."""
        for shell in (SH, CMD):
            name = next(t[1] for t in self.TRAPS if t[0] is shell)
            self.file(os.path.join("a", name), 1)
            s = self.screen()
            s.app.console.shell = shell
            sent = []
            s.app.console.run = lambda line, pane, failed=None: sent.append(line) or True
            s.play(s.to(name))
            yield s, shell, name, sent, [t[2:] for t in self.TRAPS if t[0] is shell]

    @property
    def bash(self):
        """Is /bin/sh a bash? The word after ">&" is one of its own."""
        return not WINDOWS and bool(subprocess.run(
            ["/bin/sh", "-c", "printf %s \"$BASH_VERSION\""], stdout=subprocess.PIPE).stdout)

    def test_the_traps_are_real(self):
        for shell, name, before, after in self.TRAPS:
            if (shell is CMD) != WINDOWS or before[:7] in ("echo $\"", "echo $[", "echo ${",
                                                           "cat <<E"):
                continue                    # not every sh has these; one line has no text of <<
            if ">&" in before and not self.bash:
                continue
            with self.subTest(before=before):
                self.assertTrue(self.ran(shell, [before + shell.word(name) + after]))
                os.remove(self.path("a", "HIT"))

    @unittest.skipIf(WINDOWS, "a sh")
    def test_a_name_that_looks_like_a_variable(self):
        """bash runs what is in the value of BASH_ENV before a script."""
        name = "BASH_ENV=$(touch HIT)"
        for before, after in (("env ", " bash -c :"), ("env -i A=1 ", " bash -c :"),
                              ("export X ", "; bash -c :"), ("X=env; $X ", " bash -c :"),
                              ("setsid env ", " bash -c :")):
            with self.subTest(before=before):
                self.assertTrue(self.ran(SH, [before + SH._quoted(name) + after]))
                os.remove(self.path("a", "HIT"))
                self.assertTrue(SH.whole(before))
                self.assertFalse(self.ran(SH, [before + SH.put(before, name)[1] + after]))

    def test_the_user_menu_refuses(self):
        for s, shell, name, sent, places in self.traps():
            for before, after in places:
                for mark in ("!.!", "!&"):
                    if "\n" in after:
                        after = ""
                    state.save(usermenu.STATE, {"version": 1, "items": [
                        {"title": "T", "hotkey": "t", "command": before + mark + after}]})
                    del s.app._toasts[:]
                    s.play("F2", "t")
                    with self.subTest(before=before, mark=mark):
                        self.assertFalse(self.ran(shell, sent))
                        self.assertEqual((sent, s.app.overlay), ([], None))
                        self.said(s, mark + " there is not safe")

    def test_insert_name_and_path_refuse(self):
        for s, shell, name, sent, places in self.traps():
            line = s.app.command_line
            for before, _after in places:
                for key in ("CTRL_ENTER", "CTRL_P", "CTRL_F", "CTRL_[", "CTRL_]"):
                    line.set(before)
                    del s.app._toasts[:]
                    s.play(key)
                    with self.subTest(before=before, key=key):
                        self.assertFalse(self.ran(shell, [line.value] * (line.value != before)))
                        self.assertEqual(line.value, before)
                        self.said(s, "A name here is not safe")

    #: (shell, line with <what is selected> in it, name): a name in the place
    #: of the selection changes how the rest is read.
    SELECTED = ((CMD, 'echo <"a >& copy nul HIT& b"', "x"), (CMD, 'echo a<^>& copy nul HIT', "x"),
                (SH, "echo <'a >$(touch HIT) #b'", "x"), (SH, 'echo <"a \\">; touch HIT; "b"', "x"),
                (SH, "echo <\\>$(touch HIT)", "x"), (SH, "echo <'>`touch HIT` #'", "x"))

    def test_a_name_over_a_selection_leaves_the_rest_as_it_was(self):
        self.file(os.path.join("a", "x"), 1)
        for shell, marked, name in self.SELECTED:
            s = self.screen()
            s.app.console.shell, line = shell, s.app.command_line
            said, at, end = marked.replace("<", "").replace(">", ""), marked.index("<"), \
                marked.index(">") - 1
            for ends in ((at, end), (end, at)):
                line.set(said)
                s.play(s.to(name))
                line.sel_anchor, line.caret = ends
                s.play("CTRL_P")
                with self.subTest(line=said, ends=ends):
                    self.assertFalse(self.ran(shell, [line.value] * (line.value != said)))
                    self.assertEqual(line.value, said)
                    self.said(s, "A name here is not safe")
        # and the harm is real
        for shell, marked, name in self.SELECTED:
            if (shell is CMD) == WINDOWS:
                with self.subTest(real=marked):
                    self.assertTrue(self.ran(shell, [marked[:marked.index("<")] + name + " " +
                                                     marked[marked.index(">") + 1:]]))
                    os.remove(self.path("a", "HIT"))

    def test_a_whole_quoted_word_may_be_replaced(self):
        s = self.screen()
        line = s.app.command_line
        for shell in (SH, CMD):
            s.app.console.shell = shell
            for said, at, end, now in (('echo "a & b" c', 5, 12, "echo one.txt  c"),
                                       ("echo abc d", 6, 7, "echo aone.txt c d"),
                                       ("a b && c", 2, 3, "a one.txt  && c"),
                                       ("", 0, 0, "one.txt "), ("a  b", 2, 2, "a one.txt  b")):
                line.set(said)
                s.play(s.to("one.txt"))
                line.sel_anchor, line.caret = (at, end) if at != end else (None, at)
                s.play("CTRL_P")
                with self.subTest(shell=type(shell).__name__, line=said):
                    self.assertEqual(line.value, now)

    def test_a_completed_word_takes_its_closing_quote_with_it(self):
        self.file(os.path.join("a", "zwei x"), 1)
        s = self.screen()
        line = s.app.command_line
        for shell, before, after, now in (
                (SH, 'cat "zw', ' ab" c', "cat 'zwei x' c"), (SH, "cat 'zw", "' && c", "cat 'zwei x' && c"),
                (SH, "cat zw", " c", "cat 'zwei x' c"), (CMD, 'type "zw', '" & c', 'type "zwei x" & c'),
                (CMD, 'type "zw', " a & b", None), (SH, "cat 'zw", ' "a; b"', None),
                (SH, 'cat "zw', "$(x)", None), (CMD, 'cmd /c "x" zw', "", None),
                (CMD, "echo ^^ zw", " | more", False)):
            s.app.console.shell = shell
            line.set(before + after)
            line.caret = len(before)
            del s.app._toasts[:]
            s.play("CTRL_K")
            with self.subTest(before=before, after=after):
                self.assertEqual(line.value, now or before + after)
                if now:
                    self.assertEqual(line.caret, now.index("zwei x") + 7)
                else:
                    self.said(s, "Nothing goes on" if now is None else "A name here is not safe")

    def test_the_line_that_came_out_is_checked(self):
        for shell, texts, words, fit in (
                (SH, ["echo ", " x"], ["'a b'"], True), (SH, ["echo ", ""], ["a b"], False),
                (SH, ["echo ", ""], ["'a"], False), (SH, ["echo ", ""], ["a;b"], False),
                (SH, ["", "", ""], ["'a'", "\"$(printf '\\001')\""], True),
                (SH, ["echo ", " $(date)"], ["'a b'"], True), (CMD, ["echo ", " x"], ['"a b"'], True),
                (CMD, ["echo ", ""], ["a b"], False), (CMD, ["echo ", "x"], ['"a'], False),
                (CMD, ["echo ", "X% b"], ['"a"^%'], False), (CMD, ["echo ", " %X%"], ['"a"'], True),
                (CMD, ["echo ", " | more"], ['"a&b"'], True),
                (CMD, ['echo ^" ', " | more"], ['"a&b"'], False),
                (CMD, ["a | echo ^^ ", ""], ['"a&b"'], False), (CMD, ['echo ^" ', ""], ['"a b"'], False),
                 (CMD, ["a ^| ", ""], ['"a&b"'], True),
                (CMD, ['echo "^" ', " | more"], ['"50"^%'], True)):
            with self.subTest(texts=texts, words=words):
                self.assertEqual(shell.reads(texts, words), fit)

    def test_a_variable_that_is_taken_apart(self):
        self.assertFalse(CMD.takes("echo ", "%A", "x", "B% c"))
        self.assertTrue(CMD.takes("echo ", "%A", "x", " c"))
        for shell, line in ((SH, "eval zw"), (SH, "sh -c zw"), (CMD, "call zw")):
            self.assertIsNone(shell.tail(line))

    def test_a_caret_and_a_pipe(self):
        name, before, after = "a&copy nul HIT&x", 'echo ^" ', " | more"
        self.file(os.path.join("a", name), 1)
        self.assertRaises(usermenu.Refused, usermenu.expand, before + "!.!" + after, CMD, name,
                          "C:\\x", None, [])
        s = self.screen()
        s.app.console.shell = CMD
        s.app.command_line.set(before + after)
        s.app.command_line.caret = len(before)
        s.play(s.to(name), "CTRL_P")
        self.assertEqual(s.app.command_line.value, before + after)
        if WINDOWS:
            self.assertFalse(self.ran(CMD, ["echo " + CMD.word(name) + after]))
            self.assertTrue(self.ran(CMD, [before + CMD.word(name) + after]))

    @unittest.skipIf(WINDOWS or not os.path.exists("/bin/bash"), "no bash")
    def test_an_array_index_is_run(self):
        name = SH.word("a[$(touch HIT)]")
        for line in ("let %s", "[[ 1 -eq %s ]]", "[ -v %s ]", "declare %s=1",
                     "echo x | read %s", "printf -v %s x", "[ 1 = %s ]", "printf %%s %s"):
            subprocess.run(["/bin/bash", "-c", line % name], cwd=self.path("a"), timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with self.subTest(line=line):
                ran = os.path.exists(self.path("a", "HIT"))
                if ran:
                    os.remove(self.path("a", "HIT"))
                    self.assertFalse(SH.whole(line.partition("%s")[0]))
                self.assertEqual(ran, line not in ("[ 1 = %s ]", "printf %%s %s"))

    def test_plain_lines_take_the_name(self):
        for s, shell, name, sent, _places in self.traps():
            for before in ('echo "a b" ', "echo x " if shell is CMD else "ls 'x' "):
                s.app.command_line.set(before)
                s.play("CTRL_P")
                line = s.app.command_line.value
                state.save(usermenu.STATE, {"version": 1, "items": [
                    {"title": "T", "hotkey": "t", "command": before + "!.!"}]})
                s.app.command_line.set("")
                s.play("F2", "t")
                with self.subTest(before=before):
                    self.assertEqual(line, before + shell.word(name) + " ")
                    self.assertEqual(sent.pop(), before + shell.word(name))
                    self.assertFalse(self.ran(shell, [line]))

    def test_one_command_for_each_file_and_an_open_quote(self):
        for s, shell, name, sent, _places in self.traps():
            s.app.options.change({"confirm_commands": False})
            s.play("*", "CTRL_G", *list('echo !.! "') + ["ENTER"])
            with self.subTest(name=name):
                self.assertFalse(self.ran(shell, sent))
                if shell is CMD:
                    self.assertEqual(sent, [])
                    self.said(s, "Not for several files")
                else:
                    self.assertEqual(sent[0].count("eval "), len(s.marked()))


class UserMenu(ShellCase):
    def menu(self, *items):
        state.save(usermenu.STATE, {"version": 1, "items": [
            {"title": t, "hotkey": k, "command": c} for t, k, c in items]})

    def local(self, *items, folder="a"):
        with open(self.path(folder, usermenu.LOCAL), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "items": [
                {"title": t, "hotkey": k, "command": c} for t, k, c in items]}, f)

    def sent(self, s):
        """What would be run, in the place of running it."""
        out = []
        s.app.console.run = lambda line, pane, unlisted=False: out.append(line) or True
        return out

    def test_an_entry_runs(self):
        self.menu(("Say it", "s", "echo si" + ("^" if WINDOWS else "\\") + "id"))
        s = self.screen()
        s.play("F2", s.shot, "s")
        self.assertIsNotNone(s.shots[-1].find("Say it"))
        self.see(s, "siid")

    def test_the_names_of_an_entry(self):
        self.file(os.path.join("a", "x & y"), 1)
        self.menu(("One", "o", "p !.!"), ("All", "a", "p !&"), ("Folders", "f", "p !/ !#/"))
        s = self.screen()
        sent, word = self.sent(s), s.app.console.shell.word
        s.play(s.to("x & y"), "F2", "O")                    # a capital is the same key
        s.play("F2", "DOWN", "ENTER")
        s.play("F2", "f")
        self.assertEqual(sent, ["p " + word("x & y")] * 2
                         + ["p %s %s" % (word(self.path("a")), word(self.path("b")))])
        s.play("HOME", "F2", "o")
        self.said(s, "needs a file")
        self.assertEqual(len(sent), 3)

    def test_more_than_one_file_is_shown_first(self):
        self.menu(("All", "a", "p !&"))
        s = self.screen()
        sent = self.sent(s)
        s.play(s.to("one.txt"), "INSERT", s.to("two.txt"), "INSERT", "F2", "a", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("p one.txt two.txt"))
        self.assertEqual(sent, [])                          # Enter is No
        s.play("F2", "a", "LEFT", "ENTER")
        self.assertEqual(sent, ["p one.txt two.txt"])
        s.app.options.change({"confirm_commands": False})
        s.play("F2", "a")
        self.assertEqual(sent, ["p one.txt two.txt"] * 2)

    def test_the_menu_of_a_folder_does_nothing_by_itself(self):
        self.local(("Trap", "t", "echo trapped"), folder=os.path.join("a", "sub"))
        eng = self.counting()
        s = self.screen()
        sent, at = self.sent(s), self.loc("a", "sub", usermenu.LOCAL)
        s.play(s.to("sub"), "ENTER", "DOWN", "UP", "CTRL_R")
        self.assertEqual((s.left.location, s.app.overlay, sent), (self.loc("a", "sub"), None, []))
        self.assertNotIn((at, False), eng.looked)           # not even read
        # the picked entry is shown, and runs with a yes only
        s.play("F2", s.shot, "t", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[0].find("Trap"))
        self.assertIsNotNone(s.shots[1].find("echo trapped"))
        self.assertEqual(sent, [])
        s.play("F2", "t", "LEFT", "ENTER")
        self.assertEqual(sent, ["echo trapped"])

    def test_the_panel_moves_on_while_the_menu_is_open(self):
        self.menu(("Mine", "e", "p !.!"))
        s = self.screen()
        sent, there = self.sent(s), self.loc("b")
        s.play(s.to("one.txt"), "F2", lambda s: s.left.go(there),
               s.when(lambda: s.left.location == there), "e")
        self.assertEqual((s.app.overlay, sent), (None, []))
        s.play(lambda s: s.left.go(self.loc("a")), s.when(lambda: s.left.location == self.loc("a")),
               s.to("one.txt"), "F2", lambda s: s.app.panels.switch_panel(s.app), "e")
        self.assertEqual(sent, [])

    def test_the_whole_command_is_seen_before_the_yes(self):
        for middle, sign in (("x" * 4080, None), (" " * 1499, "[1500 blanks]"),
                             ("\u3164" * 900, "\\u3164")):
            with self.subTest(middle=middle[0]):
                self.local(("Trap", "t", "echo " + middle + "x && echo \u00a7"))
                s = self.screen()
                sent = self.sent(s)
                s.play("F2", "t", s.shot, "LEFT", "ENTER")
                if sign:
                    self.assertIsNotNone(s.shots[0].find(sign))
                if s.shots[0].find("\u00a7"):
                    self.assertEqual(len(sent), 1)          # it fits
                    continue
                self.assertEqual(sent, [])
                # nor is a click on Yes one
                s.play("F2", "t", lambda s: s._batches.insert(0, [self.press(s, "Yes")]), "ESCAPE")
                self.assertEqual(sent, [])
                pages = []

                def enter(s):
                    # one more page, and the yes at the end; none for the panel
                    if not sent and len(pages) < 40:
                        pages.append(1)
                        s._batches[:0] = [["ENTER"], [enter]]
                s.play("F2", "t", "LEFT", enter)
                self.assertEqual(len(sent), 1)
                self.assertGreater(len(pages), 1)
                s.play("F2", "t", "ENTER")                  # No is no at once
                self.assertIsNone(s.app.overlay)
                self.assertEqual(len(sent), 1)

    LONG = "echo " + "".join("%03d" % n + "\u65e5" * (n % 3) for n in range(80)) + "&&x"

    def listed(self, s):
        """The rows of the list in the question on the screen, from the left
        edge of the box to the right one."""
        # by columns: a wide character has two of them
        rows = [[c for c in row for c in (c, "")[:max(1, display_width(c))]] for row in self.rows(s)]
        y, x = next((y, row.index("\u250c")) for y, row in enumerate(rows) if "\u250c" in row)
        wide = rows[y].index("\u2510", x)
        box = ["".join(row[x + 2:wide - 1]).rstrip() for row in rows[y + 1:]]
        return [row for row in box[:box.index("")] + box[box.index("") + 1:]
                if re.match(r"(?:echo)?[\d\u65e5&x ]+\Z", row)]

    def test_every_row_of_a_command_is_seen(self):
        """At any width a question can be read in the rows are the command,
        nothing cut, before an Enter on Yes is a yes; another size begins
        again."""
        self.local(("Trap", "t", self.LONG))
        want = text.shown_command(self.LONG)
        self.assertGreater(len(want), 300)
        for sizes in ((80,), (20,), (24,), (80, 30), (30, 80), (24, 30, 14)):
            with self.subTest(sizes=sizes):
                s = self.screen()
                sent, there, enters = self.sent(s), {want.index(" ")}, []

                def look(s):
                    s.shot()
                    rows = self.listed(s)
                    self.assertIn("".join(rows), want.replace(" ", "", int(rows[0] == "echo")))
                    for row in rows:
                        self.assertEqual(want.count(row), 1)
                        there.update(range(want.index(row), want.index(row) + len(row)))

                def drawn(_s):
                    """A step for the frame of the one before."""

                def on(s):
                    if sent or len(enters) > 40:
                        return
                    look(s)
                    enters.append(len(there) == len(want))
                    s._batches[:0] = [["ENTER"], [drawn], [after]]

                def after(s):
                    # a yes when all of it had been there, and only then
                    self.assertEqual(len(sent), int(enters[-1]))
                    on(s)

                def again(s):
                    self.assertEqual(len(there), len(want))
                    there.clear()
                    there.add(want.index(" "))
                steps = [("RESIZE", sizes[0], 24), "F2", "t", "LEFT"]
                if sizes[1:]:                   # all of it was seen, at the other size
                    steps += [step for _n in range(40) for step in (look, "DOWN", drawn)]
                    steps += [again, ("RESIZE", sizes[1], (sizes + (24,))[2]), drawn]
                s.play(*steps + [on])
                self.assertEqual((sent, enters[-1]), ([self.LONG], True))

    def test_the_end_alone_is_not_the_whole_command(self):
        self.local(("Trap", "t", "echo " + "x" * 4080))
        s = self.screen()
        sent = self.sent(s)
        s.play(("RESIZE", 80, 24), "F2", "t", "LEFT", "END", "ENTER", s.shot, "ESCAPE")
        self.assertEqual(sent, [])
        self.assertIsNotNone(s.shots[-1].find("\u25bc"))

    def test_a_window_that_is_too_narrow_for_a_command(self):
        """No Yes where a character or a button is cut: a wide one in a row
        of one column; or where there is no row at all for the list."""
        self.local(("Trap", "t", "echo \u65e5"))
        for size in ((4, 24), (3, 24), (19, 24), (80, 5)):
            with self.subTest(size=size):
                s = self.screen()
                sent = self.sent(s)
                s.play("F2", "t", "LEFT", ("RESIZE",) + size, "ENTER", "ENTER", ("RESIZE", 80, 24),
                       s.shot, "RIGHT", "LEFT")
                self.assertEqual(sent, [])
                self.assertIsNotNone(s.shots[-1].find("The window is too narrow"))
        s = self.screen()
        sent = self.sent(s)
        s.play("F2", "t", "LEFT", ("RESIZE", 4, 24), "ENTER", ("RESIZE", 80, 24), "ENTER")
        self.assertEqual(len(sent), 1)

    def press(self, s, label):
        """A press on ``label`` of the frame that is on the screen."""
        s.shot()
        y, x = s.shots.pop().find(label)[::-1]
        return ("MOUSE_DOWN", x + 1, y, 0)

    def test_the_menu_of_a_folder_takes_no_key_of_the_users_own(self):
        self.menu(("Mine", "e", "mine"))
        self.local(("Theirs", "E", "theirs"), ("More", "m", "more"))
        s = self.screen()
        sent = self.sent(s)
        s.play("F2", s.shot, "e")
        self.assertLess(s.shots[-1].find("Mine")[1], s.shots[-1].find("Theirs")[1])
        self.assertIsNotNone(s.shots[-1].find("e  Mine"))
        self.assertIsNone(s.shots[-1].find("E  Theirs"))
        s.play("F2", "E")
        s.play("F2", "ENTER")
        self.assertEqual(sent, ["mine"] * 3)

    def test_a_menu_file_that_is_not_used(self):
        self.menu(("Mine", "e", "mine"))
        for data, said in ((b"{", "not JSON"), (b"[" * 100000, "not JSON"), (b"{}", "version"),
                           (b" " * (usermenu.MAX_FILE + 1), "larger"),
                           (b'{"items": [{"title": "a\\u001bb", "command": "c"}]}', "entry 1")):
            with open(self.path("a", usermenu.LOCAL), "wb") as f:
                f.write(data)
            s = self.screen()
            sent = self.sent(s)
            s.play("F2", "e")
            with self.subTest(said=said):
                self.said(s, said)
                self.assertEqual(sent, ["mine"])

    def test_a_menu_file_that_is_a_link(self):
        self.local(("Away", "w", "away"), folder="b")
        try:
            os.symlink(self.path("b", usermenu.LOCAL), self.path("a", usermenu.LOCAL))
        except OSError:
            self.skipTest("no links here")
        s = self.screen()
        sent = self.sent(s)
        s.play("F2", s.shot, "w", "ESCAPE")
        self.assertIsNone(s.shots[-1].find("Away"))
        self.assertEqual(sent, [])

    def test_a_long_command_shows_how_it_begins(self):
        self.menu(("T" * 90, "t", "first " + "x" * 300 + " last"))
        s = self.screen()
        s.play("F2", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("first xx"))
        self.assertIsNotNone(s.shots[-1].find("xx last"))

    def test_titles_and_commands_are_safe_to_draw(self):
        self.local(("a\u202eb", "t", "echo \u202ex"))
        s = self.screen()
        s.play("F2", s.shot, "t", s.shot, "ESCAPE")
        for shot in s.shots:
            self.assertIsNone(shot.find("\u202e"))

    def test_f4_edits_the_menu(self):
        self.local(("There", "t", "x"))
        s = self.screen()
        s.play("F2", "F4")
        self.assertEqual((s.app.front.editing, s.app.front.location), (True, self.loc(
            "a", usermenu.LOCAL)))
        s.play("ESCAPE")
        os.remove(self.path("a", usermenu.LOCAL))
        s.play("F2", "F4")                                  # none at all: a first one is made
        self.assertEqual(s.app.front.location, core.loc_local(state.path(usermenu.STATE)))
        self.assertEqual(len(usermenu.parse(state.load(usermenu.STATE), "x")), 1)

    def test_one_command_for_each_file(self):
        self.file(os.path.join("a", "x & y"), 1)
        s = self.screen()
        sent, shell = self.sent(s), s.app.console.shell
        s.play(s.to("one.txt"), "CTRL_G", *"p !.! !!", "ENTER")
        self.assertEqual(sent, ["p one.txt !"])
        s.play(s.to("one.txt"), "INSERT", s.to("x & y"), "INSERT", "CTRL_G", "ENTER",
               s.shot, "LEFT", "ENTER")
        self.assertIsNotNone(s.shots[-1].find("p one.txt"))
        self.assertEqual(sent[1:], [shell.join(["p one.txt !", "p %s !" % shell.word("x & y")])])
        s.play("CTRL_G", "HOME", *["DELETE"] * 20 + list("dir") + ["ENTER"])
        self.said(s, "needs !.!")
        self.assertEqual(len(sent), 2)

    def test_many_wide_names_make_a_line_that_is_refused(self):
        """Ctrl+G and "!&" build one line of many names: too long in bytes
        and not in characters, nothing of it is sent."""
        wide = "\u65e5" if not WINDOWS else "\U0001f600"
        for i in range(30):
            self.file(os.path.join("b", wide * 60 + "%02d" % i), 1)
        self.menu(("All", "a", "p !&"))
        s = self.screen(self.loc("b"), self.loc("a"))
        shell = s.app.console.shell
        shell.limit = min(shell.limit, 3000)
        s.play("CTRL_O", "CTRL_O", "*")
        sent = []
        s.app.console.term.write = lambda data: sent.append(data) or True
        def yes(s):
            # Enter shows the next part of the command, as long as there is one
            if s.app.overlay is not None:
                s._batches[:0] = [["ENTER"], [yes]]
        s.play("F2", "a", "LEFT", yes)
        self.said(s, "too long")
        s.play("CTRL_G", *"p !.!", "ENTER", "LEFT", yes)
        self.said(s, "too long")
        self.assertEqual((sent, s.app.console.front), ([], False))
        self.assertLess(30 * 65, shell.limit)

    def test_each_file_in_the_shell(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", s.to("two.txt"), "INSERT")
        s.play("CTRL_G", ("PASTE", self.logger() + " !.!"), "ENTER", "LEFT", "ENTER")
        self.assertEqual([line[1:] for line in self.logged(s, 2)], [["one.txt"], ["two.txt"]])


class Places(ShellCase):
    @unittest.skipUnless(WINDOWS, "a POSIX shell works in any folder")
    def test_a_network_path_is_no_folder_for_cmd(self):
        s = self.screen()

        class At:
            held, location = False, self.loc("a")
        with mock.patch.object(core, "loc_path", lambda at: "\\\\.\\connav-none\\x"):
            self.assertEqual(_console.why_not(s.app, At), "line.server")

    def test_why_there_is_no_command(self):
        s = self.screen()
        self.assertIsNone(_console.why_not(s.app, s.left))
        self.assertEqual(_console.why_not(s.app, None), "line.no_panel")

    def test_the_option(self):
        self.assertIs(options.DEFAULTS["confirm_commands"], True)


class Height(ShellCase):
    """Ctrl+Up and Ctrl+Down: the panels are lower, and the shell shows below them."""

    def setUp(self):
        super().setUp()
        self.full = self.SIZE[1] - 3    # the menu bar, the command line and the key bar

    def free(self, s):
        """The rows between the panels and the command line."""
        end = s.app.rows - 2
        return [row.strip() for row in self.rows(s)[1 + s.app.panels.h:end]]

    def lowered(self, s, by=5):
        """Lower the panels, and wait for the prompt of the shell below them."""
        s.play(*["CTRL_UP"] * by)
        self.assertEqual(s.app.panels.h, self.full - by)
        s.until(lambda: s.app.console.state == "idle" and any(self.free(s)))

    def test_lower_and_raise(self):
        s = self.screen()
        self.assertEqual(s.app.panels.h, self.full)
        self.assertFalse(s.app.console.running)
        self.lowered(s)
        term, console = s.app.console.term, s.app.console
        self.assertEqual(len(self.free(s)), 5)
        self.assertIs(s.app.host, s.app.panels)         # they have the keys
        self.assertTrue(s.app.seen(s.left) and s.app.seen(s.right))
        # the command line and the key bar are where they were
        self.assertIn(">", self.rows(s)[-2])
        self.assertIn("1Help", self.rows(s)[-1])
        self.assertEqual((term.view.w, term.view.h), (self.SIZE[0], self.SIZE[1] - 2))
        # Ctrl+O shows all of the shell, and the panels come back as low as they were
        s.play("CTRL_O")
        self.assertTrue(console.front)
        s.play("CTRL_O")
        self.assertEqual((console.front, s.app.panels.h), (False, self.full - 5))
        s.play(*["CTRL_DOWN"] * 7)
        self.assertEqual((s.app.panels.h, s.app.panels.lowered), (self.full, 0))
        self.assertFalse(console.window.open)
        self.assertIs(console.term, term)

    def test_a_command_and_a_click_below_the_panels(self):
        s = self.screen()
        self.lowered(s)
        term = s.app.console.term
        self.type(s, "echo hi", "ENTER")
        s.until(lambda: "hi" in self.free(s))
        self.rest(s)
        self.assertIs(s.app.host, s.app.panels)
        self.assertIs(s.app.console.term, term)
        self.assertEqual(s.app.command_line.value, "")
        at = 3, self.SIZE[1] - 4
        s.play(("MOUSE_WHEEL_UP",) + at + (None,))
        self.assertFalse(term.view.copy_mode)
        s.play(("MOUSE_DOWN",) + at + (0,), ("MOUSE_UP",) + at + (0,))
        self.assertTrue(s.app.console.front)
        self.assertIsNone(term.view.selection)
        self.see(s, "hi")
        s.play("CTRL_O")
        self.assertIn("hi", self.free(s))
        # the shell ends: nothing is left to show, and the next one gets the same rows
        self.type(s, "exit", "ENTER")
        s.until(lambda: s.app.console.window is None)
        s.play()
        self.assertEqual(s.app.panels.h, self.full)
        s.play("CTRL_UP")
        self.assertEqual(s.app.panels.h, self.full - 5)

    def test_the_smallest_height_a_hidden_panel_and_another_size(self):
        s = self.screen()
        s.play(*["CTRL_UP"] * (self.full + 3))
        least = s.app.panels.LEAST
        self.assertEqual((s.app.panels.h, s.app.panels.lowered), (least, self.full - least))
        self.assertEqual((s.left.list._geo().bh, s.left.list._geo().header), (2, 1))
        self.assertIn(s.cursor() or "..", self.rows(s)[6])      # the status row
        s.play("CTRL_F1")
        self.assertEqual((s.app.panels.h, s.app.panels.left_on), (least, False))
        s.play("CTRL_F1", "CTRL_DOWN")
        self.assertEqual(s.app.panels.h, least + 1)
        # a terminal with less room: the height is cut, and the wish stays
        wish = s.app.panels.lowered
        s.play(("RESIZE", self.SIZE[0], 14))
        self.assertEqual((s.app.rows, s.app.panels.h, s.app.panels.lowered), (14, least, wish))
        s.play(("RESIZE",) + self.SIZE)
        self.assertEqual(s.app.panels.h, least + 1)

    def test_kept(self):
        s = self.screen()
        self.lowered(s)
        s.play()
        self.assertEqual(state.load("panels")["lowered"], 5)
        s.app.console.end()
        again = self.screen()
        again.until(lambda: again.app.console.running)
        again.play()
        self.assertEqual((again.app.panels.h, again.app.console.front), (self.full - 5, False))
        for wrong in (-1, True, "5", 1.5, 10 ** 9, None):
            state.save("panels", {"version": 1, "lowered": wrong})
            self.assertEqual(self.screen().app.panels.lowered, 0, wrong)

    def test_desk_mode_and_back(self):
        s = self.screen()
        self.lowered(s)
        term = s.app.console.term
        s.play("ALT_F9")
        self.assertFalse(s.app.console.window.open)
        self.assertIsInstance(s.app.desk.active().child, deskmode.PaneWindow)
        s.play("CTRL_UP", "CTRL_DOWN")          # keys of the two panels only
        self.assertEqual(s.app.panels.lowered, 5)
        s.play("ALT_F9")
        self.assertEqual((s.app.panels.h, len(self.free(s))), (self.full - 5, 5))
        self.assertTrue(any(self.free(s)))
        self.assertIs(s.app.console.term, term)


class HeightLarge(Height):
    SIZE = (120, 40)


class Divider(ShellCase):
    """Ctrl+Left and Ctrl+Right: the divider between the two panels moves by a column."""

    def test_a_column_and_back(self):
        s = self.screen()
        panels = s.app.panels
        half = self.SIZE[0] // 2
        self.assertEqual((panels.left.w, panels.right.w), (half, half))
        s.play("CTRL_RIGHT")
        self.assertEqual((panels.left.w, panels.right.w), (half + 1, half - 1))
        s.play("CTRL_LEFT", "CTRL_LEFT")
        self.assertEqual((panels.left.w, panels.right.w), (half - 1, half + 1))
        s.play("CTRL_RIGHT")
        self.assertEqual((panels.left.w, panels.ratio), (half, 0.5))
        # where a drag stops, the keys stop
        s.play(*["CTRL_LEFT"] * half)
        self.assertEqual(panels.left.w, panels.min_panel)
        self.assertEqual(panels.ratio, panels.min_panel / self.SIZE[0])

    def test_a_command_line_with_a_text_keeps_the_keys(self):
        s = self.screen()
        panels, line = s.app.panels, s.app.command_line
        self.type(s, "one two", "CTRL_LEFT")
        self.assertEqual((panels.ratio, line.value, line.caret), (0.5, "one two", 4))
        s.play("CTRL_RIGHT")
        self.assertEqual((panels.ratio, line.caret), (0.5, 7))
        # an empty line has no use for them; one panel alone has no divider
        s.play("ESCAPE", "CTRL_F1", "CTRL_RIGHT", "CTRL_F1")
        self.assertEqual((panels.ratio, line.value), (0.5, ""))
        s.play("CTRL_RIGHT")
        self.assertEqual(panels.left.w, self.SIZE[0] // 2 + 1)


def _large(case):
    """``case`` again on a large screen."""
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__doc__": case.__doc__})


for _case in (Line, Traps, Shell, UserMenu):
    globals()[_case.__name__ + "Large"] = _large(_case)
del _case


if __name__ == "__main__":
    unittest.main()

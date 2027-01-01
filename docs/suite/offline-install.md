# Offline install packages for Linux

`tools/pack_linux.py` makes `.tar.gz` archives that install convu, conmux and connav on a Linux machine with no network, no pip, no compiler and no root.

## Where the programs come from

| `--from` | Takes | For |
|---|---|---|
| a folder, for example `D:\console_ui` | the committed state of that checkout; `--commit` picks another commit | pre-releases |
| `testpypi` | the newest versions on test.pypi.org, pre-releases included | pre-releases |
| `pypi` | the newest releases on pypi.org; a package that has only pre-releases there is refused | releases |

Without `--from` it is the checkout the packager is in. Uncommitted edits are not packed; the packager names the edited files.

With `pypi` and `testpypi` nothing is compiled: the binaries are those of the published wheels. The packager still needs Linux (WSL on Windows) with Rust, because it reads the licences of the crates there, and a network. `MANIFEST.json` lists every downloaded file with its SHA-256, to compare with the index. The installer and `SECURITY-REVIEW.md` come from the checkout of the packager, so read the review against the published versions before you deliver it. `--source`, `--commit` and `--skip-build` need a folder.

## Which archive

| Client | Command options | Archive |
|---|---|---|
| Allows no binaries, or the review has to be short | `--rust no` | `conui-<release>-<modules>-py.tar.gz` |
| Allows binaries that are approved by hash | `--rust yes` | `conui-<release>-<modules>-rust-linux-x86_64.tar.gz` |
| Wants to read all code or build the binaries itself | add `--source` | `conui-<release>-<modules>-source.tar.gz` |

`--rust both` makes the first two in one run. `<release>` is the library version and the short commit, for example `1.1.2-6589928`. From an index it is the library version, the index and a short code for the versions of all packages, for example `1.1.2-pypi-1b87446`.

| Module | Brings along | Without Rust |
|---|---|---|
| `convu` | console_ui | yes |
| `conmux` | console_ui | yes |
| `console_ui` | - | yes; the library alone, no start script |
| `connav` | console_ui, convu | no; `--rust no` is refused |

Put all programs of one client into one archive. The installer refuses an archive that lacks a program the client already has, because both share one library folder.

## Make the archives

```sh
python tools/pack_linux.py --modules convu,conmux --rust both --source
python tools/pack_linux.py --modules convu,conmux,connav --rust yes --source
python tools/pack_linux.py --modules convu,conmux --rust yes --from pypi
python tools/pack_linux.py --modules convu,conmux,connav --rust yes --from testpypi
```

On Windows the build and the check run in WSL; `--distro NAME` picks the distribution. The first run builds the Rust parts of the chosen programs for CPython 3.9 to 3.14 and takes about 5 minutes. `--skip-build` uses these binaries again. It is refused when `rust/` has changed since, or when the last build was without connav and connav is chosen now. `--pythons 3.9,3.12` packs fewer Python versions.

Output goes to `dist/linux-pack/`. Every archive is then installed, started and removed once by `tools/pack_linux_check.sh`, without a network and in a home folder of its own. An archive that fails is renamed to `*.FAILED`.

## Deliver

1. Send the archive.
2. Send the content of `<archive>.sha256` by another way, for example by phone or a signed mail. A hash that travels with the archive proves nothing about its origin.
3. Point the security team to `SECURITY-REVIEW.md` in the archive. It names the open issues of conmux and connav.
4. Keep the archive. The packager gives the same bytes again only with the same Python and the same binaries.

## At the client

```sh
sha256sum conui-*.tar.gz
tar -xzf conui-*.tar.gz
cd conui-*/
sh install.sh --check
sh install.sh
```

`README.txt` in the archive has the rest: another prefix, going back to the release before, removal.

| Message of the installer | Meaning |
|---|---|
| `Python 3.9 or newer is needed` | RHEL 8 has 3.6 by default; 3.9 is an extra package there |
| `can be written by its group`, `belongs to another user` | another user could change the programs; choose another `--prefix` |
| `Rust core: does not load; the programs run in Python` | wrong Python version, `noexec`, or a control such as `fapolicyd`; the lines below it name the file and its hash |
| `connav needs its binaries` | wrong Python version, CPU or glibc; nothing is installed |
| `its helper program does not start` | `noexec` or `fapolicyd`; connav works, but `ssh` cannot ask for a password |
| `This package does not, and installing it would break that` | the archive lacks a program that is installed; make one with all of them |

## Limits

- x86_64 and glibc 2.28 or newer for the Rust parts, so for connav always: RHEL 8 and later. The pure Python archive has no such limit.
- RHEL 8 has OpenSSH 8.0. connav connects there with keys and the agent; for a password it needs 8.5.
- Python is not in the archive.
- The archives are not signed.

## Not verified

- An install on RHEL 8 itself, or on another system with glibc 2.28.
- The Rust parts on Python 3.10 to 3.14. The check runs only the Python of the build machine, 3.9 so far.
- Hosts with `fapolicyd` running.
- connav against a real `ssh` server.

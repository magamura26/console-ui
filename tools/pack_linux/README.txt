OFFLINE INSTALL PACKAGE FOR LINUX

PACKAGE names the release and the programs in this folder:

    convu     viewer and editor for text and other files
    conmux    terminal multiplexer: sessions that outlive the terminal
    connav    file manager with two panels

No network, no root, no pip and no compiler are needed.

NEEDS
    Python 3.9 or newer. On RHEL 8 that is an extra package.
    A terminal with UTF-8.
    With the Rust core (rust=yes in PACKAGE): x86_64, glibc 2.28 or newer, and
    one of the Python versions in the line pythons=. Where the core does not
    fit, convu and conmux run in Python; connav cannot be installed there.
    connav needs OpenSSH 8.5 or newer when ssh has to ask for a password.

CHECK, changes nothing
    sh install.sh --check

INSTALL
    sh install.sh                           into ~/.local
    sh install.sh --prefix /opt/conui       into another folder
    sh install.sh --python /path/python3    with a certain Python

    Every file is compared with SHA256SUMS first. When one differs, nothing is
    installed. A prefix that other users can change is refused.

START
    ~/.local/bin/convu FILE
    ~/.local/bin/conmux new -s work
    ~/.local/bin/connav
    or without the path when ~/.local/bin is in PATH.

    Without installing, from this folder:
    sh run.sh convu FILE

NEW RELEASE
    Unpack it and run its install.sh with the same --prefix. The release before
    stays, and the installer prints the command that goes back to it. A conmux
    server that is running takes the new release with: conmux upgrade

REMOVE
    sh uninstall.sh                         everything
    sh uninstall.sh --release NAME          one release that is not in use
    Settings and saved sessions stay. The script names their folders.

FOR THE SECURITY REVIEW
    SECURITY-REVIEW.md   what the programs do on a machine, and known issues
    SHA256SUMS           hash of every file
    MANIFEST.json        commit, versions, binaries with hash and glibc version
    COMPONENTS.json      component list, CycloneDX
    THIRD-PARTY.txt      licence texts of the crates (only with the Rust core)

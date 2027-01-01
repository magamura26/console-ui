"""Put the helper program for the questions of ssh into finished ConNAV wheels.

    python tools/connav_wheels.py HELPER_DIR WHEEL_DIR TAG

HELPER_DIR holds the one wheel maturin built from rust/connav-askpass, for the
same platform. Every connav-*TAG*.whl in WHEEL_DIR gets that program as
connav/_askpass (Windows: connav/_askpass.exe), where the engine looks for it.

maturin packs what lies in apps/connav, and a build script may have left a
helper there: an old one, or that of the other system in a checkout that
Windows and WSL share. Such a file is left out. Standard library only.
"""
import base64
import hashlib
import os
import sys
import zipfile
from pathlib import Path

PROGRAM = "connav-askpass"


def helper_in(folder):
    """(name in the package, bytes) of the program in the wheel in *folder*."""
    # maturin names it after the pyproject.toml it finds above the crate
    wheels = list(Path(folder).glob("*.whl"))
    if len(wheels) != 1:
        sys.exit("expected one wheel of %s in %s, found %d" % (PROGRAM, folder, len(wheels)))
    with zipfile.ZipFile(wheels[0]) as z:
        found = [n for n in z.namelist() if n.split("/")[-1] in (PROGRAM, PROGRAM + ".exe")]
        if len(found) != 1:
            sys.exit("expected one program in %s, found %r" % (wheels[0].name, found))
        return "connav/_askpass" + (".exe" if found[0].endswith(".exe") else ""), z.read(found[0])


def add_helper(wheel, name, data):
    """Write *wheel* anew with the program *name* and a RECORD that lists it."""
    wheel = Path(wheel)
    new = wheel.with_name(wheel.name + ".new")
    try:
        with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(new, "w", zipfile.ZIP_DEFLATED) as out:
            records = [n for n in old.namelist() if n.endswith(".dist-info/RECORD")]
            if len(records) != 1:
                sys.exit("%s has no RECORD" % wheel.name)
            for info in old.infolist():
                if info.filename != records[0] and not info.filename.startswith("connav/_askpass"):
                    out.writestr(info, old.read(info), zipfile.ZIP_DEFLATED)
            record = old.getinfo(records[0])
            info = zipfile.ZipInfo(name, record.date_time)
            info.create_system = 3
            info.external_attr = 0o100755 << 16     # pip keeps the right to start it
            out.writestr(info, data, zipfile.ZIP_DEFLATED)
            lines = [line for line in old.read(record).decode("utf-8").splitlines()
                     if not line.startswith("connav/_askpass")]
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
            lines.insert(0, "%s,sha256=%s,%d" % (name, digest, len(data)))
            out.writestr(record, "\n".join(lines) + "\n", zipfile.ZIP_DEFLATED)
        os.replace(new, wheel)
    finally:
        if new.exists():
            new.unlink()


def main(helper_dir, wheel_dir, tag):
    name, data = helper_in(helper_dir)
    if name.endswith(".exe") != ("win" in tag):
        sys.exit("the program in %s is not for %s" % (helper_dir, tag))
    wheels = sorted(Path(wheel_dir).glob("connav-*%s*.whl" % tag))
    if not wheels:
        sys.exit("no connav wheel for %s in %s" % (tag, wheel_dir))
    for wheel in wheels:
        add_helper(wheel, name, data)
    print("%s put into %d wheels for %s" % (name, len(wheels), tag))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])

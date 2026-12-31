#!/usr/bin/env python3
"""Put wimlib where VEIM and veim.spec look for it: build/wimlib/.

    python packaging/wimlib.py

On Windows its author's build is downloaded. On Linux and macOS the library is
built from source, which needs a C compiler, make and pkg-config. Without
libntfs-3g it is under the LGPL, and needs nothing but the system's C library.
"""
import glob
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "build", "wimlib")
VERSION = "1.14.5"
BASE = "https://wimlib.net/downloads/"
WINDOWS = (f"wimlib-{VERSION}-windows-x86_64-bin.zip",
           "2f446d6fa3866582175f1a22a7be198eeee0aec7aba5b4e04ad25c99eae2d265")
SOURCE = (f"wimlib-{VERSION}.tar.gz",
          "84221a3abd5b91228f15f8e6065c335a336237b5738197b75bf419eea561a194")


def fetch(name: str, sha256: str) -> io.BytesIO:
    with urllib.request.urlopen(BASE + name, timeout=60) as reply:
        data = reply.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{name} is not the file it should be")
    return io.BytesIO(data)


def from_windows_build() -> None:
    with zipfile.ZipFile(fetch(*WINDOWS)) as archive:
        for name in ("libwim-15.dll", "COPYING.txt", "COPYING.LGPL.txt"):
            with open(os.path.join(TARGET, name), "wb") as out:
                out.write(archive.read(name))


def from_source() -> None:
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=fetch(*SOURCE)) as archive:
            archive.extractall(folder)
        source = os.path.join(folder, f"wimlib-{VERSION}")

        def run(*command: str) -> None:
            subprocess.run(command, cwd=source, check=True)
        run("./configure", "--without-ntfs-3g", "--without-fuse", "--enable-shared",
            "--disable-static")
        run("make", f"-j{os.cpu_count() or 2}", "libwim.la")
        name = "libwim.15.dylib" if sys.platform == "darwin" else "libwim.so.15"
        built, = glob.glob(os.path.join(source, ".libs", name))
        copy = os.path.join(TARGET, name)
        shutil.copyfile(built, copy)        # follows the link to the file itself
        run("strip", *(["-x"] if sys.platform == "darwin" else []), copy)
        for licence in ("COPYING", "COPYING.LGPL"):
            shutil.copyfile(os.path.join(source, licence),
                            os.path.join(TARGET, licence + ".txt"))


def main() -> None:
    os.makedirs(TARGET, exist_ok=True)
    from_windows_build() if sys.platform == "win32" else from_source()
    print("\n".join(sorted(os.listdir(TARGET))))


if __name__ == "__main__":
    main()

"""What veim.spec tells the systems about a build: its version, and the oldest
macOS it starts on. Apart from the spec so that it can be tested."""
import os
import re
from importlib import metadata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_version() -> str:
    with open(os.path.join(ROOT, "src", "__init__.py"), encoding="utf-8") as handle:
        return re.search(r'__version__ = "([^"]+)"', handle.read()).group(1)


def numbers_of(version: str) -> str:
    """"1.4.0" of "1.4.0-alpha.1": the fields the systems compare hold numbers
    only."""
    return version.partition("-")[0]


def macos_minimum(wheel: str = "") -> str:
    """The macOS version the installed Qt asks for, from its wheel's tag:
    "cp310-abi3-macosx_14_0_universal2" is 14.0.

    Not from the libraries inside, which disagree with each other. The tag is
    what pip goes by, and so what Qt promises to run on.
    """
    if not wheel:
        wheel = metadata.distribution("PySide6_Essentials").read_text("WHEEL") or ""
    versions = {(int(major), int(minor))
                for major, minor in re.findall(r"^Tag: .*-macosx_(\d+)_(\d+)_", wheel, re.M)}
    if not versions:
        raise SystemExit("the installed PySide6 does not say which macOS it needs")
    # One tag for each it can be installed on; the oldest is the requirement.
    return "{}.{}".format(*min(versions))


def windows_version_info(version: str):
    """What Explorer's Details tab and the task manager show for VEIM.exe."""
    from PyInstaller.utils.win32 import versioninfo as vi

    numbers = tuple(int(n) for n in numbers_of(version).split(".")) + (0,)
    strings = {
        "CompanyName": "Cir0cuit",
        "FileDescription": "VEIM - Ventoy Easy ISO Manager",
        "FileVersion": version,
        "InternalName": "VEIM",
        "LegalCopyright": "MIT License",
        "OriginalFilename": "VEIM.exe",
        "ProductName": "VEIM",
        "ProductVersion": version,
    }
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            # US English, in Unicode.
            vi.StringFileInfo([vi.StringTable(
                "040904B0", [vi.StringStruct(k, v) for k, v in strings.items()])]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])]),
        ])

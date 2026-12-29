"""Drive detection.

The regression these guard against: every directory under /mnt and /media was
offered as a drive whether or not anything was mounted on it. An empty
leftover directory reports the root filesystem's capacity through
shutil.disk_usage(), so the picker filled up with phantom drives all claiming
the system disk's free space.
"""
import ctypes
import json
import os
from types import SimpleNamespace

import pytest

from src.core import disk_layout
from src.core import drive as drive_mod
from src.core.disk_layout import DiskFacts
from src.core.drive import DriveDetector, DriveInfo
from src.core.ventoy_config import OLD_DEFAULT_THEME

# As it was before the suite's own fixture replaced it.
get_windows_drives = DriveDetector._get_windows_drives

# Mount points are a Linux artefact and so are the paths below: these tests
# feed POSIX paths through os.path.realpath(), which on Windows turns /mnt/usb
# into C:\mnt\usb. The scan they cover never runs there - get_drives() hands
# Windows off to the drive-letter branch - so they are skipped rather than
# rewritten in a path flavour the code never sees.
posix_paths = pytest.mark.skipif(
    os.name != "posix", reason="Linux mount-table paths",
)


# ------------------------------------------------------------- mount points

@posix_paths
def test_only_a_mount_point_is_a_volume(tmp_path):
    """Asked about a directory that is not a mount point, Qt answers for the
    mount it lives on; that answer must not pass for a drive."""
    assert drive_mod._volume_at("/") is not None
    assert drive_mod._volume_at(str(tmp_path)) is None


# -------------------------------------------------------------- linux drives

HOST_TOTAL = 250 * 1024 ** 3
HOST_FREE = 100 * 1024 ** 3


@pytest.fixture
def linux_media(tmp_path, monkeypatch):
    """Stand-ins for /media, /run/media and /mnt, plus the mount table.

    Every path reports the host filesystem's capacity, which is exactly what an
    unmounted directory does in real life.
    """
    if os.name != "posix":
        pytest.skip("Linux mount-table paths")

    roots = []
    for name in ("media", "run-media", "mnt"):
        path = tmp_path / name
        path.mkdir()
        roots.append(str(path))

    table = {}  # mount point -> (fstype, read_only)

    def volume(path):
        """QStorageInfo over `table`: the longest mount point holding `path`."""
        path = os.path.realpath(path)
        root = max((m for m in table if path == m or path.startswith(m + os.sep)),
                   key=len, default="")
        fstype, read_only = table.get(root, ("", False))
        return SimpleNamespace(isValid=lambda: bool(root), rootPath=lambda: root,
                               fileSystemType=lambda: fstype.encode(),
                               device=lambda: b"",
                               isReadOnly=lambda: read_only, name=lambda: "")

    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("")

    monkeypatch.setattr(drive_mod, "LINUX_MOUNT_ROOTS", tuple(roots))
    monkeypatch.setattr(drive_mod, "MOUNTINFO_PATH", str(mountinfo))
    monkeypatch.setattr(drive_mod, "QStorageInfo", volume)
    monkeypatch.setattr(drive_mod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        drive_mod.shutil, "disk_usage",
        lambda _path: (HOST_TOTAL, HOST_TOTAL - HOST_FREE, HOST_FREE),
    )
    return roots, table


def _directory(root, *parts):
    path = os.path.join(root, *parts)
    os.makedirs(path, exist_ok=True)
    return path


def _mount(table, root, *parts, fstype="exfat", read_only=False):
    path = os.path.realpath(_directory(root, *parts))
    table[path] = (fstype, read_only)
    return path


def test_unmounted_directories_are_not_drives(linux_media):
    """The reported bug: empty folders under /mnt listed as drives."""
    (media, run_media, mnt), table = linux_media
    _directory(mnt, "usb")
    _directory(mnt, "backup")
    _directory(media, "cdrom")
    mounted = _mount(table, mnt, "ventoy")

    drives = DriveDetector.get_drives()

    assert [d.path for d in drives] == [mounted]


def test_a_mounted_drive_reports_its_filesystem(linux_media):
    (_media, _run_media, mnt), table = linux_media
    _mount(table, mnt, "ventoy", fstype="exfat")

    drive = DriveDetector.get_drives()[0]

    assert drive.filesystem == "exfat"
    assert drive.total_gb == pytest.approx(250, abs=0.1)
    assert drive.warning == ""


def test_per_user_media_directories_are_searched(linux_media):
    """udisks2 mounts at /run/media/<user>/<label>; the middle directory is
    not itself a mount."""
    (_media, run_media, _mnt), table = linux_media
    _directory(run_media, "ana")
    drive_dir = _mount(table, run_media, "ana", "VENTOY")

    assert [d.path for d in DriveDetector.get_drives()] == [drive_dir]


def test_pseudo_filesystems_are_not_drives(linux_media):
    (media, _run_media, mnt), table = linux_media
    _mount(table, media, "nas", fstype="autofs")
    _mount(table, mnt, "cgroup", fstype="cgroup2")

    assert DriveDetector.get_drives() == []


def test_an_automount_point_is_never_asked_about(linux_media, monkeypatch):
    """statfs() on an autofs mount point mounts the share behind it, and blocks
    the picker for the mount timeout when that share is unreachable."""
    (media, _run_media, mnt), table = linux_media
    trap = os.path.realpath(_directory(mnt, "my nas", "inside"))
    nested = os.path.realpath(_directory(media, "ana", "share"))
    fired = _mount(table, mnt, "backup", fstype="nfs4")
    with open(drive_mod.MOUNTINFO_PATH, "w") as mountinfo:
        for path in (os.path.dirname(trap), nested, fired):
            escaped = path.replace(" ", "\\040")
            mountinfo.write(f"40 25 0:40 / {escaped} rw,relatime shared:9 - autofs systemd-1 rw,fd=45\n")
        mountinfo.write(f"41 40 0:41 / {fired} rw,relatime shared:10 - nfs4 nas:/backup rw\n")
    asked = []
    volume = drive_mod.QStorageInfo
    monkeypatch.setattr(drive_mod, "QStorageInfo", lambda path: asked.append(os.path.realpath(path)) or volume(path))

    assert [d.path for d in DriveDetector.get_drives()] == [fired]
    assert not [p for p in asked if p.startswith((os.path.dirname(trap), nested))]


def test_a_drive_reachable_from_two_roots_is_listed_once(linux_media, monkeypatch):
    (media, _run_media, _mnt), table = linux_media
    drive_dir = _mount(table, media, "VENTOY")
    # The same directory offered under a second root, as /media and
    # /media/<user> overlap on a Debian desktop.
    monkeypatch.setattr(drive_mod, "LINUX_MOUNT_ROOTS",
                        (media, os.path.dirname(media)))

    assert [d.path for d in DriveDetector.get_drives()] == [drive_dir]


def test_ventoy_drives_are_listed_first(linux_media):
    (_media, _run_media, mnt), table = linux_media
    plain = _mount(table, mnt, "photos")
    ventoy = _mount(table, mnt, "stick")
    os.makedirs(os.path.join(ventoy, "ventoy"))

    assert [d.path for d in DriveDetector.get_drives()] == [ventoy, plain]


def test_read_only_mount_is_listed_with_a_warning(linux_media):
    """Hiding it would be worse: a dirty exFAT partition gets mounted
    read-only, and the user needs to be told why VEIM cannot write to it."""
    (_media, _run_media, mnt), table = linux_media
    _mount(table, mnt, "ventoy", read_only=True)

    drive = DriveDetector.get_drives()[0]

    assert "read-only" in drive.warning


# -------------------------------------------------------------- inspect_path

def test_inspect_path_reports_the_filesystem_it_sits_on(linux_media):
    (_media, _run_media, mnt), table = linux_media
    mounted = _mount(table, mnt, "ventoy", fstype="btrfs")
    inside = _directory(mounted, "Managed_ISOs")

    assert DriveDetector.inspect_path(inside).filesystem == "btrfs"


def test_inspect_path_still_describes_a_browsed_folder(linux_media, tmp_path):
    """Browse Folder... may point anywhere; an unknown filesystem is not an
    error, it just goes unnamed."""
    folder = _directory(str(tmp_path), "isos")

    info = DriveDetector.inspect_path(folder)

    assert info is not None
    assert info.filesystem == ""
    assert info.total_gb == pytest.approx(250, abs=0.1)


def test_inspect_path_rejects_what_is_not_a_directory(tmp_path):
    missing = tmp_path / "nowhere"

    assert DriveDetector.inspect_path(str(missing)) is None


# ---------------------------------------------------- is Ventoy on this drive

@pytest.fixture
def facts(monkeypatch):
    """What the partition table is to say about the drive under test."""
    def set_facts(**known):
        monkeypatch.setattr(disk_layout, "inspect", lambda root, device: DiskFacts(**known))
    return set_facts


def _write_ventoy_json(root, data):
    os.makedirs(os.path.join(root, "ventoy"), exist_ok=True)
    with open(os.path.join(root, "ventoy", "ventoy.json"), "w", encoding="utf-8") as handle:
        handle.write(data if isinstance(data, str) else json.dumps(data))


def test_the_partition_table_outranks_what_is_on_the_drive(drive_root, facts):
    os.makedirs(os.path.join(drive_root, "ventoy", "theme"))
    facts(ventoy=False, removable=True)
    info = DriveDetector.inspect_path(drive_root)
    assert info.ventoy is False and not info.is_ventoy


def test_a_relabelled_stick_is_recognised_by_its_partitions(drive_root, facts):
    facts(ventoy=True, removable=True)
    info = DriveDetector.inspect_path(drive_root)
    assert info.ventoy is True and info.is_ventoy and info.is_removable


def test_what_veim_puts_on_a_drive_does_not_make_it_a_ventoy_drive(managed_dir, drive_root):
    """An ordinary stick, after VEIM downloaded an ISO to it and named it."""
    _write_ventoy_json(drive_root, {"menu_alias": [
        {"image": "/Managed_ISOs/a.iso", "alias": "Arch Linux"}]})

    info = DriveDetector.inspect_path(drive_root)

    assert info.has_managed_folder
    assert info.ventoy is None and not info.is_ventoy


OLD_DEFAULTS = {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/Managed_ISOs"}],
                "menu_alias": [], "theme": OLD_DEFAULT_THEME}


@pytest.mark.parametrize("content", [
    "", OLD_DEFAULTS, {"menu_alias": []}, "{ a comma too many,}"])
def test_looking_at_a_drive_writes_nothing_to_the_log(drive_root, caplog, content):
    """It is looked at every other second while something downloads."""
    _write_ventoy_json(drive_root, content)
    with caplog.at_level("DEBUG", logger="VEIM"):
        DriveDetector.inspect_path(drive_root)

    assert caplog.messages == []


def test_what_an_older_veim_wrote_does_not_count_either(drive_root):
    """VEIM up to 1.1.2 named a search root and a theme it never put there."""
    _write_ventoy_json(drive_root, OLD_DEFAULTS)
    assert not DriveDetector.inspect_path(drive_root).is_ventoy

    _write_ventoy_json(drive_root, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/Linux"}]})
    assert DriveDetector.inspect_path(drive_root).is_ventoy


def test_a_theme_that_is_on_the_drive_is_somebodys(drive_root, facts):
    facts(removable=False)
    _write_ventoy_json(drive_root, OLD_DEFAULTS)
    os.makedirs(os.path.join(drive_root, "ventoy", "theme"))
    assert not DriveDetector.inspect_path(drive_root).is_ventoy

    with open(os.path.join(drive_root, "ventoy", "theme", "theme.txt"), "w"):
        pass
    assert DriveDetector.inspect_path(drive_root).is_ventoy


@pytest.mark.parametrize("settings", [
    {"menu_alias": [], "password": [{"bootpwd": "txt#1"}]},
    "{ somebody's settings, with a comma too many",
    "[]",
])
def test_settings_of_the_users_own_show_that_ventoy_is_there(drive_root, facts, settings):
    facts(removable=False)
    _write_ventoy_json(drive_root, settings)

    assert DriveDetector.inspect_path(drive_root).is_ventoy


def test_a_ventoy_folder_counts_on_a_stick_and_not_on_a_built_in_disk(drive_root, facts):
    """D:\\ventoy is where people unpack Ventoy's installer."""
    os.makedirs(os.path.join(drive_root, "ventoy", "theme"))

    facts(removable=True)
    assert DriveDetector.inspect_path(drive_root).is_ventoy
    facts(removable=False)
    assert not DriveDetector.inspect_path(drive_root).is_ventoy


# ------------------------------------------------------------ the system disk

def test_the_disk_the_system_runs_from_is_marked(drive_root, facts, monkeypatch):
    monkeypatch.setattr(disk_layout, "disks_of", lambda root, device: frozenset({"0"}))

    facts(disks=frozenset({"0"}), ventoy=False)
    assert DriveDetector.inspect_path(drive_root).is_system
    facts(disks=frozenset({"1"}), ventoy=False)
    assert not DriveDetector.inspect_path(drive_root).is_system
    facts(disks=frozenset({"0"}), ventoy=True)
    assert not DriveDetector.inspect_path(drive_root).is_system, "a live system's own stick"
    facts()
    assert not DriveDetector.inspect_path(drive_root).is_system, "nothing known, nothing claimed"


def test_the_system_disk_is_offered_last_on_windows(monkeypatch):
    """Also when it has a library, from a time VEIM was tried out on it."""
    def info(letter, **known):
        return DriveInfo(path=letter, label="", filesystem="", total_gb=50, free_gb=1, used_gb=1,
                         free_pct=1, **{"is_ventoy": False, "is_removable": False,
                                        "has_managed_folder": False, **known})
    drives = {"C:\\": info("C:\\", is_system=True, has_managed_folder=True),
              "D:\\": info("D:\\"),
              "E:\\": info("E:\\", is_removable=True),
              "F:\\": info("F:\\", has_managed_folder=True),
              "G:\\": info("G:\\", is_ventoy=True)}
    kernel32 = SimpleNamespace(GetLogicalDrives=lambda: 0b1111100, GetDriveTypeW=lambda root: 3)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)
    monkeypatch.setattr(DriveDetector, "inspect_path", staticmethod(drives.get))

    assert [d.path[0] for d in get_windows_drives()] == ["G", "F", "E", "D", "C"]


# ------------------------------------------------- which folder is the library

def test_browsing_to_managed_isos_opens_the_folder_that_holds_it(drive_root):
    managed = os.path.join(drive_root, "Managed_ISOs")
    assert DriveDetector.library_root(managed) == drive_root
    assert DriveDetector.library_root(managed + "/") == drive_root
    assert DriveDetector.library_root(os.path.join(drive_root, "managed_isos")) == drive_root
    assert DriveDetector.library_root(os.path.join(managed, "Managed_ISOs")) == drive_root, \
        "the second library an earlier VEIM made there"
    assert DriveDetector.library_root(drive_root) == drive_root


@pytest.fixture
def volume_at(monkeypatch, drive_root):
    """`drive_root` as the root of a volume of its own."""
    real = drive_mod.QStorageInfo

    def volume(path):
        whole = real(path)
        return SimpleNamespace(
            isValid=lambda: True, rootPath=lambda: os.path.realpath(drive_root).replace(os.sep, "/"),
            fileSystemType=whole.fileSystemType, isReadOnly=lambda: False,
            device=lambda: b"", name=lambda: "")
    monkeypatch.setattr(drive_mod, "QStorageInfo", volume)
    return os.path.realpath(drive_root)


def test_a_folder_on_a_drive_with_a_library_points_to_that_library(volume_at, managed_dir):
    inside = os.path.join(volume_at, "Linux", "old")
    os.makedirs(inside)

    assert DriveDetector.enclosing_library(inside) == volume_at
    assert DriveDetector.enclosing_library(volume_at) == "", "that is the library"


def test_a_folder_on_a_drive_that_boots_points_to_its_root(volume_at, facts):
    inside = os.path.join(volume_at, "Linux")
    os.makedirs(inside)
    assert DriveDetector.enclosing_library(inside) == "", "a plain drive: any folder will do"

    facts(ventoy=True)
    assert DriveDetector.enclosing_library(inside) == volume_at


def test_the_system_volume_is_never_the_library_meant(volume_at, managed_dir, monkeypatch):
    inside = os.path.join(volume_at, "isos")
    os.makedirs(inside)
    monkeypatch.setattr(DriveDetector, "_is_system_volume", staticmethod(lambda root: True))

    assert DriveDetector.enclosing_library(inside) == ""


# ------------------------------------------------------- a drive comes or goes

def test_the_signature_changes_with_the_drives_and_nothing_else(tmp_path, monkeypatch):
    table = tmp_path / "mountinfo"
    system = "25 1 259:2 / / rw shared:1 - ext4 /dev/nvme0n1p2 rw\n"
    stick = "90 25 8:17 / /run/media/ana/Ventoy rw shared:9 - exfat /dev/sdb1 rw\n"
    container = "95 25 0:60 / /var/lib/containers/overlay rw - overlay overlay rw\n"
    monkeypatch.setattr(drive_mod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(drive_mod, "MOUNTINFO_PATH", str(table))
    monkeypatch.setattr(drive_mod, "LINUX_MOUNT_ROOTS", ("/media", "/run/media", "/mnt"))

    table.write_text(system)
    before = DriveDetector.signature()
    table.write_text(system + container)
    assert DriveDetector.signature() == before
    table.write_text(system + stick)
    assert DriveDetector.signature() != before

    table.unlink()
    assert DriveDetector.signature() == "", "never an exception"

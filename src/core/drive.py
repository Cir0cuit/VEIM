"""Finding the drive VEIM manages.

The Linux half is deliberately paranoid about what counts as a drive. Desktops
leave empty directories lying around under /mnt and /media, and
`shutil.disk_usage()` on one of those answers for whatever filesystem the
directory itself lives on -- so an unused /mnt/usb would otherwise be listed as
a drive advertising the root filesystem's free space. Only paths the kernel
says are mount points are offered.
"""
import ctypes
import json
import os
import re
import shutil
import platform
from dataclasses import dataclass, replace
from pathlib import Path
from typing import FrozenSet, Iterator, List, Optional, Set, Tuple
from PySide6.QtCore import QStorageInfo
from src.core import disk_layout
from src.core.logger import log
from src.core.ventoy_config import OLD_DEFAULT_THEME

MANAGED_FOLDER = "Managed_ISOs"

# Where Linux desktops put removable media: udisks2 uses /run/media/<user>/ on
# Fedora and its relatives and /media/<user>/ on Debian and its relatives, and
# /mnt is where people mount things by hand.
LINUX_MOUNT_ROOTS = ("/media", "/run/media", "/mnt")

MOUNTINFO_PATH = "/proc/self/mountinfo"

# Kernel bookkeeping that can turn up under those roots. None of it can hold an
# ISO, and an autofs placeholder in particular reports a capacity that has
# nothing to do with the drive it stands in for.
PSEUDO_FILESYSTEMS = frozenset({
    "autofs", "binfmt_misc", "bpf", "cgroup", "cgroup2", "configfs", "debugfs",
    "devpts", "devtmpfs", "efivarfs", "fuse.gvfsd-fuse", "fuse.portal",
    "fusectl", "hugetlbfs", "mqueue", "proc", "pstore", "ramfs", "rpc_pipefs",
    "securityfs", "selinuxfs", "sysfs", "tracefs",
})


# What Qt calls FAT12 to FAT32: Windows "FAT32" or "FAT", Linux "vfat" or
# "msdos", macOS "msdos". exFAT is a different filesystem without the limit.
FAT_FILESYSTEMS = frozenset({"fat32", "fat", "vfat", "msdos"})
FAT_MAX_FILE_BYTES = 4 * 1024 ** 3 - 1


def max_file_size(folder: str) -> Optional[int]:
    """The largest file `folder` can hold, in bytes. None when there is no
    limit worth naming or the filesystem is unknown."""
    return FAT_MAX_FILE_BYTES if filesystem_of(folder).lower() in FAT_FILESYSTEMS else None


def filesystem_of(folder: str) -> str:
    """"exFAT", or "" when that cannot be told. On Windows without Qt, which
    stops every thread of Python while it waits for the drive."""
    if os.name == "nt":
        root, name = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(64)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if (kernel32.GetVolumePathNameW(ctypes.c_wchar_p(os.path.abspath(folder)), root, 1024)
                and kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 64)):
            return name.value
        return ""
    volume = QStorageInfo(folder)
    return bytes(volume.fileSystemType()).decode(errors="replace") if volume.isValid() else ""


def _room(total: int, used: int, free: int) -> dict:
    """What DriveInfo says about it."""
    gb = 1024 ** 3
    return dict(total_gb=round(total / gb, 2), free_gb=round(free / gb, 2),
                used_gb=round(used / gb, 2), free_bytes=free,
                free_pct=round(free / total * 100, 1) if total > 0 else 0.0)


@dataclass
class DriveInfo:
    path: str
    label: str
    filesystem: str
    total_gb: float
    free_gb: float
    used_gb: float
    free_pct: float
    is_ventoy: bool
    is_removable: bool
    has_managed_folder: bool
    warning: str = ""
    # What the partition table proves, None when it cannot be read. is_ventoy
    # is this when it is known, and otherwise goes by what is on the drive.
    ventoy: Optional[bool] = None
    # On the disk the operating system runs from.
    is_system: bool = False
    free_bytes: int = 0

    def measured_again(self) -> "DriveInfo":
        """The same drive as it is now. What it is does not change, and Qt,
        which knows it, stops every thread while it waits for the drive."""
        total, used, free = shutil.disk_usage(self.path)
        return replace(self, **_room(total, used, free))


def _volume_at(path: str) -> Optional[QStorageInfo]:
    """The volume mounted exactly at `path`, or None if nothing is mounted there.

    This is the check that keeps empty directories out of the drive list: Qt
    reads the kernel's mount table and answers for any other directory with the
    mount it lives on.
    """
    volume = QStorageInfo(path)
    if volume.isValid() and volume.rootPath() == os.path.realpath(path):
        return volume
    return None


def _device(volume: QStorageInfo) -> str:
    return bytes(volume.device()).decode(errors="replace")


def _system_disks() -> FrozenSet[str]:
    """The disks the running system is on, by the names disk_layout gives them."""
    if platform.system() == "Windows":
        return disk_layout.disks_of(os.environ.get("SystemDrive", "C:") + "\\", "")
    found = frozenset()
    # An image-based Linux shows an overlay as "/", over a real one here.
    for root in ("/", "/sysroot"):
        volume = QStorageInfo(root)
        if volume.isValid():
            found |= disk_layout.disks_of(root, _device(volume))
    return found


def _set_up_by_somebody(config_file: Path) -> bool:
    """Whether a ventoy.json holds more than what VEIM writes into one.

    Read here rather than through VentoyConfig, which reads it to change it
    and logs what it finds: this is asked every few seconds.
    """
    try:
        content = config_file.read_text(encoding="utf-8-sig")
        data = json.loads(content) if content.strip() else {}
    except (OSError, ValueError, RecursionError):
        return True
    if not isinstance(data, dict):
        return True
    ours = {"menu_alias"}
    # VEIM up to 1.1.2 wrote these two as well.
    if data.get("control") == [{"VTOY_DEFAULT_SEARCH_ROOT": "/Managed_ISOs"}]:
        ours.add("control")
    if (data.get("theme") == OLD_DEFAULT_THEME
            and not (config_file.parent / "theme" / "theme.txt").exists()):
        ours.add("theme")
    return bool(set(data) - ours)


def _looks_like_ventoy(folder: Path, volume_label: str, removable: Optional[bool]) -> bool:
    """The guess for a drive whose partition table cannot be read.

    VEIM makes Managed_ISOs and ventoy/ventoy.json itself, on whatever drive it
    is given, so neither shows that Ventoy is there. More in ventoy.json than
    menu names does: somebody has set Ventoy up. So does a volume labelled as
    Ventoy labels its own, and a ventoy folder, where Ventoy keeps its themes
    and plugins - but not on a disk that is built in, which is where people
    unpack Ventoy's installer.
    """
    if "ventoy" in volume_label.lower():
        return True
    ventoy = folder / "ventoy"
    try:
        contents = set(os.listdir(ventoy))
    except OSError:
        return False
    if "ventoy.json" in contents:
        if _set_up_by_somebody(ventoy / "ventoy.json"):
            return True
        contents.discard("ventoy.json")
        if not contents:
            return False
    return removable is not False


def _automount_points() -> Set[str]:
    """Mount points where an automount (autofs) has not fired yet.

    Nothing may ask about one: QStorageInfo's statfs(), like opening it, mounts
    the share behind it, and waits out the mount timeout (90 s under systemd)
    when that share is unreachable. The kernel's mount table says which they are
    without touching them.
    """
    top = {}
    try:
        with open(MOUNTINFO_PATH, encoding="utf-8", errors="replace") as table:
            for line in table:
                # 36 25 0:52 / /mnt/nas rw,relatime shared:9 - autofs systemd-1 rw
                if " - " in line:
                    # A later line for the same path is a mount on top of it:
                    # once the automount has fired, the share is a drive.
                    top[line.split(" ")[4]] = line.split(" - ", 1)[1].split(" ")[0]
    except OSError:
        return set()
    # The kernel writes a space, tab or backslash in a path as octal ("\040").
    return {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)
            for path, fstype in top.items() if fstype == "autofs"}


def _list_subdirs(root: str) -> List[str]:
    """Immediate subdirectories of `root`; empty when it cannot be read."""
    try:
        with os.scandir(root) as entries:
            return sorted(entry.path for entry in entries if entry.is_dir())
    except OSError as e:
        # A missing root is normal; another user's 0700 media directory is not
        # worth a warning either.
        if os.path.isdir(root):
            log.debug(f"Could not scan {root}: {e}")
        return []


class DriveDetector:
    """
    Cross-platform removable and Ventoy drive detector.
    Supports Windows, Linux, and macOS.
    """

    @staticmethod
    def get_drives() -> List[DriveInfo]:
        system = platform.system()
        if system == "Windows":
            return DriveDetector._get_windows_drives()
        elif system == "Linux":
            return DriveDetector._get_linux_drives()
        elif system == "Darwin":
            return DriveDetector._get_macos_drives()
        else:
            return []

    @staticmethod
    def inspect_path(path_str: str) -> Optional[DriveInfo]:
        """Inspects any given directory path and returns DriveInfo."""
        p = Path(path_str)
        if not p.exists() or not p.is_dir():
            return None

        try:
            total, used, free = shutil.disk_usage(str(p))
            room = _room(total, used, free)
            total_gb = room["total_gb"]

            has_managed = (p / MANAGED_FOLDER).exists()
            label = p.name or str(p)

            # The volume the path lives on, mount point or not, so a folder the
            # user browsed to still reports its filesystem.
            volume = QStorageInfo(str(p))
            fs_name = bytes(volume.fileSystemType()).decode()
            read_only = volume.isReadOnly()
            root = volume.rootPath()
            volume_label = volume.name()
            if platform.system() == "Windows":
                label = volume_label or label
            elif not volume_label and root == os.path.realpath(p):
                volume_label = p.name       # mounted under its own label

            facts = disk_layout.inspect(root, _device(volume)) if root else disk_layout.DiskFacts()
            is_ventoy = facts.ventoy
            if is_ventoy is None:
                is_ventoy = _looks_like_ventoy(p, volume_label, facts.removable)
            # Not the stick a live system was started from: that one is wanted.
            is_system = not facts.ventoy and bool(facts.disks & _system_disks())
            warning = ""
            if total_gb < 0.5:
                warning = "Small partition (possibly EFI/VTOYEFI). Select Ventoy Data partition instead."
            elif read_only:
                warning = "Mounted read-only. Remount it writable before adding ISOs."

            return DriveInfo(
                path=str(p.resolve()),
                label=label,
                filesystem=fs_name,
                **room,
                is_ventoy=is_ventoy,
                is_removable=bool(facts.removable),
                has_managed_folder=has_managed,
                warning=warning,
                ventoy=facts.ventoy,
                is_system=is_system,
            )
        except Exception as e:
            log.warning(f"Failed to inspect path {path_str}: {e}")
            return None

    @staticmethod
    def signature() -> str:
        """Changes when a drive comes or goes, and touches none of them, so it
        can be asked for every second or two without waking a disk up.

        A new drive can show up here before its volume can be read: look again
        shortly after a change.
        """
        try:
            system = platform.system()
            if system == "Windows":
                import ctypes
                return hex(ctypes.windll.kernel32.GetLogicalDrives())
            if system == "Darwin":
                return "\n".join(sorted(os.listdir("/Volumes")))
            # Only what is mounted where drives are looked for: containers and
            # portals mount and unmount all day.
            roots = tuple(root + "/" for root in LINUX_MOUNT_ROOTS)
            with open(MOUNTINFO_PATH, encoding="utf-8", errors="replace") as table:
                return "".join(line for line in table
                               if " - " in line and line.split(" ")[4].startswith(roots))
        except Exception as e:
            log.debug(f"Could not tell which drives there are: {e}")
            return ""

    @staticmethod
    def library_root(path: str) -> str:
        """The folder to open when `path` was chosen.

        Managed_ISOs is where the ISOs are, so it is what people browse to, but
        it is the folder holding it that VEIM opens. Opening Managed_ISOs
        itself would start a second, empty library inside the first.
        """
        folder = os.path.abspath(path)
        # Until there is none: that second library may already have been made.
        while os.path.basename(folder).lower() == MANAGED_FOLDER.lower():
            folder = os.path.dirname(folder)
        return folder

    @staticmethod
    def enclosing_library(path: str) -> str:
        """The root of the volume `path` is on, when that is a drive VEIM or
        Ventoy uses and `path` is a folder somewhere below it; otherwise "".

        Any folder can hold a library, so this is something to ask about, not
        to correct.
        """
        folder = os.path.realpath(path)
        volume = QStorageInfo(folder)
        root = os.path.realpath(volume.rootPath()) if volume.isValid() else ""
        if not root or os.path.normcase(root) == os.path.normcase(folder):
            return ""
        info = DriveDetector.inspect_path(root)
        if info is None or not (info.is_ventoy or info.has_managed_folder):
            return ""
        return "" if DriveDetector._is_system_volume(root) else info.path

    @staticmethod
    def _is_system_volume(root: str) -> bool:
        """Where the system itself lives is no stick, whatever folders it has."""
        if platform.system() == "Windows":
            return root.rstrip("\\/").upper() == os.environ.get("SystemDrive", "C:").upper()
        return root == "/" or root.startswith("/System/")

    @staticmethod
    def _get_windows_drives() -> List[DriveInfo]:
        import ctypes
        k32 = ctypes.windll.kernel32
        drives = []

        # Bitmask of available drives
        bitmask = k32.GetLogicalDrives()
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZABC":  # Check removable / secondary first
            idx = ord(letter) - ord('A')
            if bitmask & (1 << idx):
                drive_str = f"{letter}:\\"
                dtype = k32.GetDriveTypeW(drive_str)
                if dtype in (2, 3):  # Check removable and fixed drives (USBs can be either)
                    info = DriveDetector.inspect_path(drive_str)
                    if info:
                        # Exclude small VTOYEFI EFI partition (< 100MB) from primary suggestions
                        if info.total_gb > 0.2:
                            drives.append(info)

        # Ventoy drives first, then removable ones; the system's own disk last.
        drives.sort(key=lambda d: (d.is_ventoy, not d.is_system, d.has_managed_folder,
                                   d.is_removable), reverse=True)
        return drives

    @staticmethod
    def _linux_mounted_dirs() -> Iterator[Tuple[str, QStorageInfo]]:
        """Directories under the media roots that really do have a drive on them."""
        automounts = _automount_points()

        def subdirs(path):
            return [d for d in _list_subdirs(path) if os.path.realpath(d) not in automounts]

        for root in LINUX_MOUNT_ROOTS:
            for child in subdirs(root):
                volume = _volume_at(child)
                if volume is not None:
                    yield child, volume
                    continue
                # Nothing is mounted on this one, but it may be the per-user
                # directory udisks2 creates -- /run/media/<user>/<label> -- so
                # look one level in before writing it off. Going by the
                # directories present rather than $USER also covers a session
                # where that variable is unset or belongs to someone else.
                for grandchild in subdirs(child):
                    nested = _volume_at(grandchild)
                    if nested is not None:
                        yield grandchild, nested

    @staticmethod
    def _get_linux_drives() -> List[DriveInfo]:
        drives = []
        seen = set()

        for path, volume in DriveDetector._linux_mounted_dirs():
            if bytes(volume.fileSystemType()).decode() in PSEUDO_FILESYSTEMS:
                continue
            resolved = os.path.realpath(path)
            if resolved in seen:  # reachable from more than one root
                continue
            seen.add(resolved)

            info = DriveDetector.inspect_path(path)
            if info and info.total_gb > 0.2:
                drives.append(info)

        drives.sort(key=lambda d: (d.is_ventoy, d.has_managed_folder), reverse=True)
        return drives

    @staticmethod
    def _get_macos_drives() -> List[DriveInfo]:
        drives = []
        for path in _list_subdirs("/Volumes"):
            if os.path.basename(path).startswith("."):
                continue
            # /Volumes/Macintosh HD is a symlink to /, and an unclean eject can
            # leave an empty directory behind. Neither is a mounted volume.
            if not os.path.ismount(path):
                continue
            info = DriveDetector.inspect_path(path)
            if info and info.total_gb > 0.2:
                drives.append(info)

        drives.sort(key=lambda d: (d.is_ventoy, d.has_managed_folder), reverse=True)
        return drives

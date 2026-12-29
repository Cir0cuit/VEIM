"""What the partition table says about the disk a volume is on.

Installing Ventoy leaves a mark no other program does and that no renaming or
deleting on the data partition removes: the data partition comes first, and
right after it one of exactly 32 MB, VTOYEFI, that holds Ventoy itself. That
answers whether a drive boots, which its label and its folders do not - people
relabel their sticks, and VEIM makes the same folders on a drive that has no
Ventoy at all.

None of the three ways of reading the table needs administrator rights or
reads the disk: the system knows the layout from when the disk was plugged in.
Whatever cannot be told is None, and nothing here raises.
"""
import ctypes
import os
import platform
import plistlib
import re
import struct
import subprocess
import time
from dataclasses import dataclass
from typing import FrozenSet, List, NamedTuple, Optional

from src.core import browser
from src.core.logger import log

VTOYEFI_BYTES = 65536 * 512         # Ventoy's VENTOY_EFI_PART_SIZE
VTOYEFI_LABEL = "VTOYEFI"

SYS_BLOCK = "/sys/class/block"
BY_LABEL = "/dev/disk/by-label"
SECTOR = 512                        # what sysfs counts in, whatever the disk uses

VOLUMES = "/Volumes"                # where macOS mounts what is plugged in
DISKUTIL_TIMEOUT = 1
DISKUTIL_RETRY = 5                  # seconds, doubled with every failure in a row


class Partition(NamedTuple):
    name: str           # what the system calls it, or its number
    start: int          # only for the order they lie in
    length: int
    label: str = ""


@dataclass(frozen=True)
class DiskFacts:
    """What is known about the disk under a volume; all of it may be missing."""
    disks: FrozenSet[str] = frozenset()     # more than one under LVM or RAID
    ventoy: Optional[bool] = None
    removable: Optional[bool] = None


def is_ventoy_layout(partitions: List[Partition], own: str) -> bool:
    """Whether `own` is the data partition of a disk Ventoy was installed on.

    Partitions after VTOYEFI are fine: Ventoy can leave room at the end of the
    disk for others.
    """
    laid_out = sorted((p for p in partitions if p.length > 0), key=lambda p: p.start)
    return (len(laid_out) >= 2 and laid_out[0].name == own
            and (laid_out[1].length == VTOYEFI_BYTES or laid_out[1].label == VTOYEFI_LABEL))


def inspect(root: str, device: str) -> DiskFacts:
    """The facts about the volume mounted at `root` from `device`."""
    try:
        system = platform.system()
        if system == "Windows":
            return _inspect_windows(root)
        if system == "Linux":
            return _inspect_linux(device)
        if system == "Darwin":
            return _inspect_macos(device)
    except Exception as e:
        log.debug(f"Could not read the disk layout under {root}: {e}")
    return DiskFacts()


def disks_of(root: str, device: str) -> FrozenSet[str]:
    """Only which disks a volume is on, without asking about their layout."""
    try:
        system = platform.system()
        if system == "Windows":
            return _inspect_windows(root).disks
        if system == "Linux":
            return _linux_disks(_linux_name(device))
        if system == "Darwin":
            return _macos_disk(device)
    except Exception as e:
        log.debug(f"Could not tell which disk {root} is on: {e}")
    return frozenset()


# --- Windows -----------------------------------------------------------------

IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_DISK_GET_DRIVE_LAYOUT_EX = 0x00070050
FILE_SHARE_READ_WRITE = 3
OPEN_EXISTING = 3
DRIVE_REMOVABLE, DRIVE_FIXED = 2, 3

# DRIVE_LAYOUT_INFORMATION_EX: the partition style and count, 40 bytes about
# the disk, then one 144 byte PARTITION_INFORMATION_EX for each.
LAYOUT_HEADER = 48
LAYOUT_ENTRY = 144
MAX_PARTITIONS = 128
GPT = 1
# A "Microsoft reserved" partition is 32 MB on a disk below 16 GB.
MSR_TYPE = bytes.fromhex("16e3c9e35c0bb84d817df92df00215ae")


def parse_windows_layout(raw: bytes) -> List[Partition]:
    """The partitions in what IOCTL_DISK_GET_DRIVE_LAYOUT_EX returned."""
    count = struct.unpack_from("<I", raw, 4)[0]
    found = []
    for i in range(count):
        at = LAYOUT_HEADER + i * LAYOUT_ENTRY
        style, start, length, number = struct.unpack_from("<i4xqqI", raw, at)
        # Number 0 is an unused slot, or the box extended partitions are in.
        if number == 0 or (style == GPT and raw[at + 32:at + 48] == MSR_TYPE):
            continue
        found.append(Partition(str(number), start, length))
    return found


def _ask_device(kernel32, handle, code: int, size: int) -> Optional[bytes]:
    from ctypes import wintypes
    answer = ctypes.create_string_buffer(size)
    returned = wintypes.DWORD()
    ok = kernel32.DeviceIoControl(handle, code, None, 0, answer, size,
                                  ctypes.byref(returned), None)
    return answer.raw[:returned.value] if ok else None


def _inspect_windows(root: str) -> DiskFacts:
    from ctypes import wintypes
    # An instance of its own: argument types set on ctypes.windll.kernel32
    # would hold for everything else in the process that uses it.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    root = os.path.join(os.path.normpath(root), "")
    kind = kernel32.GetDriveTypeW(root)
    if kind not in (DRIVE_REMOVABLE, DRIVE_FIXED):
        return DiskFacts()      # a network share or an optical drive
    removable = kind == DRIVE_REMOVABLE

    # Also right for a volume mounted on a folder, which has no letter.
    volume = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeNameForVolumeMountPointW(root, volume, len(volume)):
        return DiskFacts(removable=removable)
    # No access rights asked for: enough for these questions, and refused to
    # nobody. The volume passes the one about the layout on to its disk.
    handle = kernel32.CreateFileW(volume.value.rstrip("\\"), 0, FILE_SHARE_READ_WRITE,
                                  None, OPEN_EXISTING, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return DiskFacts(removable=removable)
    try:
        number = _ask_device(kernel32, handle, IOCTL_STORAGE_GET_DEVICE_NUMBER, 12)
        layout = _ask_device(kernel32, handle, IOCTL_DISK_GET_DRIVE_LAYOUT_EX,
                             LAYOUT_HEADER + MAX_PARTITIONS * LAYOUT_ENTRY)
    finally:
        kernel32.CloseHandle(handle)
    if number is None:
        return DiskFacts(removable=removable)       # spans several disks
    _type, disk, own = struct.unpack("<III", number)
    ventoy = None if layout is None else is_ventoy_layout(parse_windows_layout(layout), str(own))
    return DiskFacts(frozenset([str(disk)]), ventoy, removable)


# --- Linux -------------------------------------------------------------------

def _read(*parts: str) -> str:
    try:
        with open(os.path.join(*parts), encoding="ascii", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _linux_name(device: str) -> str:
    """The kernel's name for a device: "sdb1", "dm-0"; "" for what is not one,
    such as the "overlay" a live system runs from."""
    if not device.startswith("/dev/"):
        return ""
    name = os.path.basename(os.path.realpath(device))
    return name if os.path.isdir(os.path.join(SYS_BLOCK, name)) else ""


def _linux_disks(name: str, depth: int = 0) -> FrozenSet[str]:
    if not name or depth > 8:
        return frozenset()
    # Encryption, LVM and RAID sit on other devices, which name their disks.
    try:
        below = os.listdir(os.path.join(SYS_BLOCK, name, "slaves"))
    except OSError:
        below = []
    if below:
        return frozenset().union(*(_linux_disks(slave, depth + 1) for slave in below))
    if _read(SYS_BLOCK, name, "partition"):
        # /sys/class/block/sdb1 leads to .../block/sdb/sdb1.
        name = os.path.basename(os.path.dirname(os.path.realpath(os.path.join(SYS_BLOCK, name))))
    return frozenset([name])


def _linux_removable(disk: str) -> bool:
    """Something that is plugged in, whether or not its medium comes out."""
    where = os.path.realpath(os.path.join(SYS_BLOCK, disk)).replace(os.sep, "/")
    return (_read(SYS_BLOCK, disk, "removable") == "1" or "/usb" in where
            # Soldered-on eMMC says "MMC" here.
            or _read(SYS_BLOCK, disk, "device", "type") == "SD")


def _inspect_linux(device: str) -> DiskFacts:
    name = _linux_name(device)
    disks = _linux_disks(name)
    if len(disks) != 1:
        return DiskFacts(disks)
    disk = next(iter(disks))
    removable = _linux_removable(disk)
    if disk == name:
        # A file system on the whole disk leaves no room for Ventoy. A disk
        # that exists only in software says nothing either way.
        physical = os.path.exists(os.path.join(SYS_BLOCK, disk, "device"))
        return DiskFacts(disks, False if physical else None, removable)
    if not _read(SYS_BLOCK, name, "partition"):
        return DiskFacts(disks, None, removable)    # encrypted, or in a volume group

    labelled = _linux_name(os.path.join(BY_LABEL, VTOYEFI_LABEL))
    folder = os.path.realpath(os.path.join(SYS_BLOCK, disk))
    partitions = []
    for entry in os.listdir(folder):
        start, length = _read(folder, entry, "start"), _read(folder, entry, "size")
        if _read(folder, entry, "partition") and start.isdigit() and length.isdigit():
            partitions.append(Partition(entry, int(start) * SECTOR, int(length) * SECTOR,
                                        VTOYEFI_LABEL if entry == labelled else ""))
    if not any(p.name == name for p in partitions):
        return DiskFacts(disks, None, removable)
    return DiskFacts(disks, is_ventoy_layout(partitions, name), removable)


# --- macOS -------------------------------------------------------------------

@dataclass
class _Diskutil:
    """What diskutil last said, and for which set of volumes."""
    volumes: object = None
    disks: Optional[List[dict]] = None      # None: it has not answered
    failures: int = 0
    ask_again: float = 0.0


_diskutil = _Diskutil()


def _macos_disk(device: str) -> FrozenSet[str]:
    """/dev/disk4s1 and /dev/disk3s1s1 are on disk4 and disk3."""
    match = re.match(r"/dev/(disk\d+)", device)
    return frozenset([match.group(1)]) if match else frozenset()


def _diskutil_list() -> List[dict]:
    """Every disk and its partitions; [] when diskutil does not say.

    It starts a program while the window waits, and the drive a library is on
    is looked at every few seconds. So one answer serves every volume until one
    comes or goes, and one that failed - it can be slow just after a stick was
    plugged in - is asked for again only after a while, longer each time.
    """
    global _diskutil
    # Mounting and ejecting make and remove a folder in /Volumes, which dates
    # it: also when a stick is swapped for another one of the same name.
    volumes = (os.stat(VOLUMES).st_mtime_ns, sorted(os.listdir(VOLUMES)))
    if volumes != _diskutil.volumes:
        _diskutil = _Diskutil(volumes)
    known = _diskutil
    if known.disks is None and time.monotonic() >= known.ask_again:
        try:
            answer = subprocess.run(
                ["/usr/sbin/diskutil", "list", "-plist"], capture_output=True,
                timeout=DISKUTIL_TIMEOUT, check=True, env=browser.system_environment())
            known.disks = plistlib.loads(answer.stdout)["AllDisksAndPartitions"]
        except Exception as e:
            log.debug(f"diskutil did not answer: {e}")
            known.ask_again = time.monotonic() + DISKUTIL_RETRY * 2 ** known.failures
            known.failures += 1
    return known.disks or []


def parse_diskutil(disks: List[dict], own: str) -> Optional[bool]:
    """Whether partition `own` is a Ventoy data partition; None when it is not
    listed, as for a volume inside an APFS container."""
    for disk in disks:
        # Listed in the order they lie in; their positions are not given.
        partitions = [Partition(p.get("DeviceIdentifier", ""), i, p.get("Size", 0),
                                p.get("VolumeName", ""))
                      for i, p in enumerate(disk.get("Partitions") or [])]
        if any(p.name == own for p in partitions):
            return is_ventoy_layout(partitions, own)
        if disk.get("DeviceIdentifier") == own:
            return None if disk.get("APFSVolumes") else False
    return None


def _inspect_macos(device: str) -> DiskFacts:
    disks = _macos_disk(device)
    if not disks:
        return DiskFacts()
    return DiskFacts(disks, parse_diskutil(_diskutil_list(), os.path.basename(device)))

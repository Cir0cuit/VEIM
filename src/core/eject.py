"""Ejecting the drive VEIM has open, so it can be unplugged.

A Ventoy stick has two partitions and is only safe to pull once both are let
go, so everything here acts on the whole device. That makes picking the wrong
one costly, and so every doubt is a no: the path has to be the root of a volume,
on one disk, on a USB or SD connection or with removable media, and not the
disk the system runs from.

Nothing here needs administrator rights or asks for a password, and nothing
forces: a drive in use stays as it is.
"""
import os
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from src.core.browser import system_environment
from src.core.drive import LINUX_MOUNT_ROOTS, MOUNTINFO_PATH
from src.core.logger import log

IN_USE = "Files on the drive are still open in another program."
CANNOT = "VEIM cannot eject this drive. Eject it with your system's own command."
REFUSED = "The system did not release the drive. Close the programs that use it and try again."
NOT_ALLOWED = ("The system does not allow VEIM to eject this drive. "
               "Eject it with your system's own command.")
STILL_WRITING = "The drive is not finished yet. Leave it plugged in and try again in a moment."
NOT_SWITCHED_OFF = ("Everything is written, but the system or another program is still using the "
                    "drive. Close what uses it, wait a minute, then unplug the drive.")
GONE = "The drive is no longer there, or it has already been ejected."

# How long a drive in use is tried again: a virus scanner or a thumbnailer
# looking at what was just written is done within that.
RETRY_SECONDS = 5.0
RETRY_PAUSE = 0.5

CHECK_SECONDS = 10      # finding out about the drive
EJECT_SECONDS = 120     # letting go of it, which first writes what is still in memory

SYS_BLOCK = "/sys/class/block"


def can_eject(path: str) -> bool:
    """Whether eject() would act on the drive at `path`."""
    return _within(CHECK_SECONDS, lambda: _find(path), None) is not None


def eject(path: str) -> str:
    """Eject the drive whose root is `path`. "" once it can be unplugged, else
    a sentence. Takes seconds, or longer while data is still being written."""
    # Even looking at the path hangs when the drive has stopped answering.
    def look():
        return _find(path) or (CANNOT if os.path.isdir(path) else GONE)

    drive = _within(CHECK_SECONDS, look, CANNOT, on_error=CANNOT)
    if isinstance(drive, str):
        return drive

    def let_go() -> str:
        _step_off(path)
        return drive()

    # The tools have time limits of their own, the call on Windows has not.
    answer = _within(EJECT_SECONDS * 3, let_go, STILL_WRITING, on_error=REFUSED)
    log.info(f"Eject {path}: {answer or 'done'}")
    return answer


def _find(path: str) -> Optional[Callable[[], str]]:
    """What ejects the drive at `path`, or None when nothing should."""
    if not os.path.isdir(path) or _runs_from(path):
        return None
    if sys.platform == "win32":
        api = _WindowsDevices()
        device = _windows_device(api, path)
        return None if device is None else lambda: _windows_eject(api, device)
    if sys.platform == "darwin":
        disk = _macos_disk(path)
        return None if disk is None else lambda: _macos_eject(disk)
    if sys.platform.startswith("linux"):
        disk = _linux_disk(path)
        return None if disk is None else lambda: _linux_eject(disk, path)
    return None


def _within(seconds: float, call: Callable, late, on_error=None):
    """The result of `call`, `late` when it takes longer than `seconds`, or
    `on_error` when it raises. A system call that hangs cannot be stopped, only
    left behind."""
    result = [late]

    def run() -> None:
        try:
            result[0] = call()
        except Exception as e:
            log.warning(f"Eject: {e}")
            result[0] = on_error

    worker = threading.Thread(target=run, name="eject", daemon=True)
    worker.start()
    worker.join(seconds)
    return result[0]


def _runs_from(path: str) -> bool:
    """Whether VEIM itself was started from this drive, as a portable copy can
    be. Its own program file then keeps the drive in use until VEIM ends."""
    volume = os.stat(path).st_dev
    for program in (sys.executable, os.environ.get("APPIMAGE", "")):
        try:
            if program and os.stat(program).st_dev == volume:
                return True
        except OSError:
            pass
    return False


def _step_off(path: str) -> None:
    """A process's current folder counts as an open file. Ours is on the drive
    when VEIM was started from a terminal there."""
    try:
        if os.stat(os.getcwd()).st_dev == os.stat(path).st_dev:
            os.chdir(os.path.expanduser("~"))
    except OSError as e:
        log.debug(f"Could not leave {path}: {e}")


def _retry(attempt: Callable[[], str]) -> str:
    """Try until it works, or for RETRY_SECONDS while the drive is held on to."""
    deadline = time.monotonic() + RETRY_SECONDS
    while True:
        answer = attempt()
        if answer not in (IN_USE, REFUSED) or time.monotonic() >= deadline:
            return answer
        time.sleep(RETRY_PAUSE)


def _run(command: List[str], timeout: float) -> Tuple[Optional[int], str]:
    """Exit code and output of a system tool; None for one that took too long."""
    env = system_environment()
    env["LC_ALL"] = "C"     # the reasons are recognised by their English text
    try:
        done = subprocess.run(
            command, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        log.warning(f"{command[0]} {command[1]} did not finish in {timeout:g} s")
        return None, ""
    if done.returncode:
        log.info(f"{' '.join(command)}: {done.stdout.strip()}")
    return done.returncode, done.stdout


# ------------------------------------------------------------------ Windows

FILE_DEVICE_DISK = 7
BUS_USB, BUS_SD = 7, 12
CAN_BE_REMOVED = 0x4        # CM_DEVCAP_REMOVABLE
VETO_OPEN_FILES = 5         # PNP_VetoOutstandingOpen
VETO_NO_RIGHTS = 12         # PNP_VetoInsufficientRights
CR_ACCESS_DENIED = 0x33


def _windows_device(api, path: str) -> Optional[int]:
    """The device to eject for the volume at `path`: the USB stick rather than
    the disk Windows sees on it."""
    number = api.disk_number(api.volume(path))
    system = api.disk_number(api.volume(os.environ.get("SystemDrive", "C:") + "\\"))
    # Without the system disk's number there is no telling that this is not it.
    if number is None or system is None or number == system:
        return None
    disk = api.disk(number)
    if disk is None:
        return None
    interface, device = disk
    bus, removable_media = api.connection(interface)
    if bus not in (BUS_USB, BUS_SD) and not removable_media:
        return None

    if api.capabilities(device) & CAN_BE_REMOVED:
        return device
    # A disk on USB hangs below the device that can be removed, with one step
    # more when it is one function of several ("&MI_00"). Never further up: the
    # next one is the hub, and that can often be ejected too.
    for _ in range(2):
        device = api.parent(device)
        name = api.name(device).upper() if device else ""
        if not name.startswith("USB\\"):
            return None
        if api.capabilities(device) & CAN_BE_REMOVED:
            return device
        if "&MI_" not in name:
            return None
    return None


def _windows_eject(api, device: int) -> str:
    def attempt() -> str:
        code, veto, by = api.request_eject(device)
        if code == 0 and veto == 0:
            return ""
        log.info(f"Eject refused: error {code:#x}, reason {veto}, by {by or 'unknown'}")
        if code == CR_ACCESS_DENIED or veto == VETO_NO_RIGHTS:
            return NOT_ALLOWED
        return IN_USE if veto == VETO_OPEN_FILES else REFUSED

    return _retry(attempt)


class _WindowsDevices:
    """The Windows calls behind the above, each doing one thing. Devices are
    opened without asking for access to their data, which any user may do."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.c, self.w = ctypes, w

        class Guid(ctypes.Structure):
            _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]

        class Interface(ctypes.Structure):      # SP_DEVICE_INTERFACE_DATA
            _fields_ = [("size", w.DWORD), ("kind", Guid), ("flags", w.DWORD),
                        ("reserved", ctypes.c_void_p)]

        class Device(ctypes.Structure):         # SP_DEVINFO_DATA
            _fields_ = [("size", w.DWORD), ("kind", Guid), ("instance", w.DWORD),
                        ("reserved", ctypes.c_void_p)]

        self.Interface, self.Device = Interface, Device
        # GUID_DEVINTERFACE_DISK
        self.disks = Guid(0x53f56307, 0xb6bf, 0x11d0,
                          (0x94, 0xf2, 0x00, 0xa0, 0xc9, 0x1e, 0xfb, 0x8b))

        pointer = ctypes.POINTER
        # Instances of our own: argument types set on ctypes.windll are shared
        # with every other user of it.
        self.kernel32 = k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetVolumeNameForVolumeMountPointW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD,
                                      pointer(w.DWORD), w.LPVOID]
        k.CloseHandle.argtypes = [w.HANDLE]

        self.setupapi = s = ctypes.WinDLL("setupapi", use_last_error=True)
        s.SetupDiGetClassDevsW.argtypes = [pointer(Guid), w.LPCWSTR, w.HWND, w.DWORD]
        s.SetupDiGetClassDevsW.restype = w.HANDLE
        s.SetupDiEnumDeviceInterfaces.argtypes = [
            w.HANDLE, w.LPVOID, pointer(Guid), w.DWORD, pointer(Interface)]
        s.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            w.HANDLE, pointer(Interface), w.LPVOID, w.DWORD, pointer(w.DWORD), pointer(Device)]
        s.SetupDiDestroyDeviceInfoList.argtypes = [w.HANDLE]

        self.cfgmgr32 = m = ctypes.WinDLL("cfgmgr32")
        m.CM_Get_Parent.argtypes = [pointer(w.DWORD), w.DWORD, w.ULONG]
        m.CM_Get_Device_IDW.argtypes = [w.DWORD, w.LPWSTR, w.ULONG, w.ULONG]
        m.CM_Get_DevNode_Registry_PropertyW.argtypes = [
            w.DWORD, w.ULONG, pointer(w.ULONG), w.LPVOID, pointer(w.ULONG), w.ULONG]
        m.CM_Request_Device_EjectW.argtypes = [
            w.DWORD, pointer(w.DWORD), w.LPWSTR, w.ULONG, w.ULONG]

    def volume(self, path: str) -> str:
        """The name of the volume mounted exactly at `path`, else ""."""
        name = self.c.create_unicode_buffer(64)
        root = os.path.join(os.path.abspath(path), "")
        if not self.kernel32.GetVolumeNameForVolumeMountPointW(root, name, len(name)):
            return ""
        return name.value.rstrip("\\")      # with it, the name is the root folder

    def _ask(self, name: str, question: int, given: bytes, size: int) -> bytes:
        """The answer to one DeviceIoControl query, b"" when there is none."""
        share_read_write, open_existing = 3, 3
        handle = self.kernel32.CreateFileW(name, 0, share_read_write, None, open_existing, 0, None)
        if handle in (None, self.w.HANDLE(-1).value):
            return b""
        try:
            answer, length = self.c.create_string_buffer(size), self.w.DWORD()
            ok = self.kernel32.DeviceIoControl(
                handle, question, given or None, len(given), answer, size,
                self.c.byref(length), None)
            return answer.raw[:length.value] if ok else b""
        finally:
            self.kernel32.CloseHandle(handle)

    def disk_number(self, name: str) -> Optional[int]:
        """Which disk a volume or a disk is. None for anything that is not on
        exactly one disk: a network share, an optical drive, a spanned volume."""
        answer = name and self._ask(name, 0x2D1080, b"", 12)   # IOCTL_STORAGE_GET_DEVICE_NUMBER
        if not answer or len(answer) < 12:
            return None
        kind = int.from_bytes(answer[:4], "little")
        return int.from_bytes(answer[4:8], "little") if kind == FILE_DEVICE_DISK else None

    def disk(self, number: int) -> Optional[Tuple[str, int]]:
        """Interface name and device of a disk."""
        c, w = self.c, self.w
        present_with_interface = 0x12
        found = self.setupapi.SetupDiGetClassDevsW(
            c.byref(self.disks), None, None, present_with_interface)
        if found in (None, w.HANDLE(-1).value):
            return None
        try:
            index = 0
            while True:
                interface = self.Interface(size=c.sizeof(self.Interface))
                if not self.setupapi.SetupDiEnumDeviceInterfaces(
                        found, None, c.byref(self.disks), index, c.byref(interface)):
                    return None
                index += 1
                needed = w.DWORD()
                self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                    found, c.byref(interface), None, 0, c.byref(needed), None)
                if not needed.value:
                    continue
                # A DWORD with the size of the fixed part, then the name.
                detail = c.create_string_buffer(needed.value)
                fixed_part = 8 if c.sizeof(c.c_void_p) == 8 else 6
                w.DWORD.from_buffer(detail).value = fixed_part
                device = self.Device(size=c.sizeof(self.Device))
                if not self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                        found, c.byref(interface), detail, needed.value, None, c.byref(device)):
                    continue
                name = c.wstring_at(c.addressof(detail) + c.sizeof(w.DWORD))
                if self.disk_number(name) == number:
                    return name, device.instance
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(found)

    def connection(self, name: str) -> Tuple[int, bool]:
        """Bus type, and whether the media can be taken out."""
        # IOCTL_STORAGE_QUERY_PROPERTY for StorageDeviceProperty: all zeroes.
        answer = self._ask(name, 0x2D1400, bytes(12), 1024)
        if len(answer) < 32:
            return 0, False
        return int.from_bytes(answer[28:32], "little"), bool(answer[10])

    def capabilities(self, device: int) -> int:
        value, size = self.w.DWORD(), self.w.ULONG(4)
        capabilities = 0x10     # CM_DRP_CAPABILITIES
        failed = self.cfgmgr32.CM_Get_DevNode_Registry_PropertyW(
            device, capabilities, None, self.c.byref(value), self.c.byref(size), 0)
        return 0 if failed else value.value

    def parent(self, device: int) -> int:
        above = self.w.DWORD()
        failed = self.cfgmgr32.CM_Get_Parent(self.c.byref(above), device, 0)
        return 0 if failed else above.value

    def name(self, device: int) -> str:
        name = self.c.create_unicode_buffer(201)     # MAX_DEVICE_ID_LEN and its end
        failed = self.cfgmgr32.CM_Get_Device_IDW(device, name, len(name), 0)
        return "" if failed else name.value

    def request_eject(self, device: int) -> Tuple[int, int, str]:
        """Error code, reason of a refusal, and who refused. With a buffer for
        the name Windows leaves telling the user to us."""
        veto, name = self.w.DWORD(), self.c.create_unicode_buffer(260)
        code = self.cfgmgr32.CM_Request_Device_EjectW(
            device, self.c.byref(veto), name, len(name), 0)
        return code, veto.value, name.value


# -------------------------------------------------------------------- Linux

class _Mount(NamedTuple):
    number: str     # major:minor
    root: str       # which folder of the file system is mounted
    point: str
    source: str


def _mounts() -> List[_Mount]:
    def plain(text: str) -> str:
        # The kernel writes a space, tab or backslash as octal ("\040").
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)

    mounts = []
    with open(MOUNTINFO_PATH, encoding="utf-8", errors="surrogateescape") as table:
        for line in table:
            # 36 25 8:17 / /media/me/Ventoy rw,relatime shared:9 - exfat /dev/sdb1 rw
            before, dash, after = line.partition(" - ")
            if dash:
                fields = before.split(" ")
                mounts.append(_Mount(fields[2], plain(fields[3]), plain(fields[4]),
                                     plain(after.split(" ")[1])))
    return mounts


def _real(path: str) -> str:
    return os.path.realpath(path)


def _read(*parts: str) -> str:
    try:
        with open(os.path.join(*parts), encoding="ascii", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _block_folder(name: str) -> str:
    """Where a block device sits in the kernel's device tree."""
    return os.path.realpath(os.path.join(SYS_BLOCK, name))


def _partitions(disk: str) -> List[str]:
    folder = _block_folder(disk)
    return [disk] + sorted(name for name in os.listdir(folder)
                           if os.path.exists(os.path.join(folder, name, "partition")))


def _mounted_on(disk: str) -> Iterator[Tuple[str, _Mount]]:
    """Every mount of the disk, with the partition it is of."""
    numbers = {_read(SYS_BLOCK, name, "dev"): name for name in _partitions(disk)}
    for mount in _mounts():
        # Some file systems (btrfs) are mounted under a number of their own;
        # the source names the partition then.
        source = os.path.basename(_real(mount.source)) if mount.source.startswith("/dev/") else ""
        name = numbers.get(mount.number) or (source if source in numbers.values() else "")
        if name:
            yield name, mount


def _linux_disk(path: str) -> Optional[str]:
    """The disk to eject for the file system mounted at `path`."""
    env = system_environment()
    if not shutil.which("udisksctl", path=env.get("PATH") or os.defpath):
        return None
    here = [mount for mount in _mounts() if mount.point == _real(path)]
    # The last one is on top. A folder of a drive can be mounted on its own as
    # well, and is not the root of the volume.
    if not here or here[-1].root != "/":
        return None

    source = os.path.basename(_real(here[-1].source))
    partition = next((name for name in os.listdir(SYS_BLOCK)
                      if _read(SYS_BLOCK, name, "dev") == here[-1].number), source)
    folder = _block_folder(partition)
    if not os.path.isdir(folder):
        return None
    if os.path.exists(os.path.join(folder, "partition")):
        folder = os.path.dirname(folder)
    disk = os.path.basename(folder)

    if not (_usb_device(disk) or _is_sd_card(disk) or _read(SYS_BLOCK, disk, "removable") == "1"):
        return None
    # Encrypted or logical volumes on top of a partition. A system started from
    # a Ventoy stick runs through one of these as well.
    if any(os.listdir(os.path.join(SYS_BLOCK, name, "holders"))
           for name in _partitions(disk)
           if os.path.isdir(os.path.join(SYS_BLOCK, name, "holders"))):
        return None
    # Mounted anywhere but where drives go, the disk has a part in the system:
    # /, /boot, or the medium a live system was started from.
    roots = tuple(root + "/" for root in LINUX_MOUNT_ROOTS)
    if not all((mount.point + "/").startswith(roots) for _, mount in _mounted_on(disk)):
        return None
    return disk


def _usb_device(disk: str) -> str:
    """The folder of the USB device the disk is on, "" when it is not on USB."""
    folder = _block_folder(disk)
    if not re.search(r"[\\/]usb\d+[\\/]", folder):
        return ""
    while os.path.basename(folder):
        if os.path.exists(os.path.join(folder, "idVendor")):
            return folder
        folder = os.path.dirname(folder)
    return ""


def _is_sd_card(disk: str) -> bool:
    # The same driver runs the soldered storage of small computers: type "MMC".
    return "mmc_host" in _block_folder(disk) and _read(SYS_BLOCK, disk, "device", "type") == "SD"


def _linux_eject(disk: str, path: str) -> str:
    """Unmount everything on the disk, then switch it off."""
    here = _real(path)
    opened = {name for name, mount in _mounted_on(disk) if mount.point == here}
    while True:
        mounted = list(_mounted_on(disk))
        if not mounted:
            break
        # The opened one last: while any is in use, the drive then stays open in
        # VEIM and can be tried again.
        partition = min((name for name, _ in mounted), key=lambda name: name in opened)
        answer = _retry(lambda: _udisks("unmount", partition))
        if answer:
            return answer
        if len(list(_mounted_on(disk))) >= len(mounted):
            return REFUSED
    device = _usb_device(disk)
    if not device or _read(device, "removable") == "fixed":
        # A card slot, or a reader built into the computer, which would be gone
        # until the next start.
        return ""
    answer = _retry(lambda: _udisks("power-off", disk))
    if answer and any(_mounted_on(disk)):
        return IN_USE       # mounted again in the meantime
    # Unmounted, everything has been written. Not being able to switch the
    # drive off as well does not make it unsafe to unplug.
    return NOT_SWITCHED_OFF if answer in (IN_USE, STILL_WRITING) else ""


def _udisks(action: str, name: str) -> str:
    code, output = _run(["udisksctl", action, "--no-user-interaction",
                         "-b", "/dev/" + name.replace("!", "/")], EJECT_SECONDS)
    if code == 0 or "NotMounted" in output:
        return ""
    if code is None:
        return STILL_WRITING
    if "part of the same device is in use" in output:
        return ""       # another card in the same reader; this one is let go
    if re.search(r"DeviceBusy|busy|in use", output):
        return IN_USE
    return NOT_ALLOWED if "NotAuthorized" in output else REFUSED


# -------------------------------------------------------------------- macOS

DISKUTIL = "/usr/sbin/diskutil"


def _macos_info(target: str) -> Dict:
    code, output = _run([DISKUTIL, "info", "-plist", target], CHECK_SECONDS / 2)
    return plistlib.loads(output.encode("utf-8")) if code == 0 else {}


def _macos_whole_disks(info: Dict) -> Set[str]:
    """The physical disks a volume is on, empty when they are not all known."""
    # An APFS volume's own "disk" is its container; the partition holding that
    # is the store. A Fusion Drive has two.
    stores = info.get("APFSPhysicalStores")
    names = ([store.get("APFSPhysicalStore", "") for store in stores] if stores
             else [info.get("ParentWholeDisk", "")])
    disks = [re.match(r"disk\d+", name) for name in names]
    return {disk.group(0) for disk in disks} if all(disks) else set()


def _macos_disk(path: str) -> Optional[str]:
    if not os.path.ismount(path):       # without starting a program for it
        return None
    info = _macos_info(path)
    if info.get("MountPoint") != _real(path):
        return None
    if info.get("BusProtocol") not in ("USB", "Secure Digital") and not info.get("RemovableMedia"):
        return None
    disks, system = _macos_whole_disks(info), _macos_whole_disks(_macos_info("/"))
    return disks.pop() if len(disks) == 1 and system and not disks & system else None


def _macos_eject(disk: str) -> str:
    def attempt() -> str:
        code, output = _run([DISKUTIL, "eject", disk], EJECT_SECONDS)
        if code == 0:
            return ""
        if code is None:
            return STILL_WRITING
        if re.search(r"could not be unmounted|dissented|busy|in use", output, re.IGNORECASE):
            return IN_USE
        return REFUSED

    return _retry(attempt)

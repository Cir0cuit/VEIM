"""Ejecting the drive.

No test here ejects anything: the decisions run against stand-ins for each
system, and the real Windows calls are only made as far as asking about the
system disk.
"""
import os
import plistlib
import subprocess
import sys
import threading
import time

import pytest

from src.core import eject


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(eject, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(eject, "RETRY_PAUSE", 0.001)


# --------------------------------------------------------------- all systems

@pytest.fixture
def found(monkeypatch, tmp_path):
    """A drive at tmp_path that VEIM did not start from."""
    monkeypatch.setattr(eject, "_runs_from", lambda path: False)
    monkeypatch.setattr(eject, "_step_off", lambda path: None)
    monkeypatch.setattr(eject.sys, "platform", "darwin")
    monkeypatch.setattr(eject, "_macos_disk", lambda path: "disk4")
    return str(tmp_path)


def test_the_answer_of_the_system_is_passed_on(found, monkeypatch):
    monkeypatch.setattr(eject, "_macos_eject", lambda disk: "" if disk == "disk4" else "wrong")
    assert eject.can_eject(found)
    assert eject.eject(found) == ""


def test_a_drive_that_is_gone_is_said_to_be_gone(found):
    missing = os.path.join(found, "missing")
    assert not eject.can_eject(missing)
    assert eject.eject(missing) == eject.GONE


def test_nothing_raises(found, monkeypatch):
    def fail(*_):
        raise OSError("device error")
    monkeypatch.setattr(eject, "_macos_eject", fail)
    assert eject.eject(found) == eject.REFUSED
    monkeypatch.setattr(eject, "_macos_disk", fail)
    assert not eject.can_eject(found)
    assert eject.eject(found) == eject.CANNOT


def test_a_call_that_hangs_is_left_behind(found, monkeypatch):
    monkeypatch.setattr(eject, "EJECT_SECONDS", 0.01)
    monkeypatch.setattr(eject, "_macos_eject", lambda disk: time.sleep(1) or "")
    assert eject.eject(found) == eject.STILL_WRITING


@pytest.mark.parametrize("where, answer", [("isdir", eject.CANNOT), ("_step_off", eject.STILL_WRITING)])
def test_a_drive_that_stopped_answering_does_not_hold_up_veim(found, monkeypatch, where, answer):
    ended = threading.Event()

    def hang(_):
        ended.wait(3)
        raise OSError("device error")   # goes no further, whenever that is

    monkeypatch.setattr(eject, "CHECK_SECONDS", 0.05 if where == "isdir" else 5)
    monkeypatch.setattr(eject, "EJECT_SECONDS", 0.02)
    monkeypatch.setattr(eject, "_macos_eject", lambda disk: "")
    monkeypatch.setattr(eject.os.path if where == "isdir" else eject, where, hang)
    start = time.monotonic()
    try:
        assert eject.eject(found) == answer
        assert time.monotonic() - start < 2
    finally:
        ended.set()


def test_the_current_folder_is_left_before_ejecting(found, monkeypatch):
    calls = []
    monkeypatch.setattr(eject, "_step_off", calls.append)
    monkeypatch.setattr(eject, "_macos_eject", lambda disk: calls.append(disk) or "")
    assert eject.eject(found) == ""
    assert calls == [found, "disk4"]


def test_a_drive_veim_was_started_from_is_not_ejected(found, monkeypatch, tmp_path):
    monkeypatch.undo()
    program = tmp_path / "VEIM.exe"
    program.write_bytes(b"")
    monkeypatch.setattr(eject.sys, "platform", "darwin")
    monkeypatch.setattr(eject, "_macos_disk", lambda path: "disk4")
    monkeypatch.setattr(eject.sys, "executable", str(program))
    assert not eject.can_eject(found)
    # An AppImage runs from a mount of its own, but its file is on the drive.
    monkeypatch.setattr(eject.sys, "executable", str(tmp_path / "missing"))
    assert eject.can_eject(found)
    monkeypatch.setenv("APPIMAGE", str(program))
    assert not eject.can_eject(found)


def test_the_current_folder_does_not_hold_the_drive(monkeypatch, tmp_path):
    drive, home = tmp_path / "drive", tmp_path / "home"
    drive.mkdir()
    home.mkdir()
    monkeypatch.chdir(drive)
    monkeypatch.setattr(eject.os.path, "expanduser", lambda _: str(home))
    eject._step_off(str(drive))
    assert os.path.samefile(os.getcwd(), home)


def test_a_drive_in_use_is_tried_again():
    answers = [eject.IN_USE, eject.REFUSED, ""]
    assert eject._retry(lambda: answers.pop(0)) == ""
    assert eject._retry(lambda: eject.IN_USE) == eject.IN_USE
    tries = []
    assert eject._retry(lambda: tries.append(1) or eject.NOT_ALLOWED) == eject.NOT_ALLOWED
    assert len(tries) == 1      # waiting does not change that


def test_tools_run_outside_the_bundle_and_under_a_time_limit(monkeypatch):
    seen = {}

    def run(command, **options):
        seen.update(options)
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(eject, "system_environment", lambda: {"MARK": "1"})
    monkeypatch.setattr(eject.subprocess, "run", run)
    assert eject._run(["tool", "action"], 3) == (None, "")
    assert seen["env"]["MARK"] == "1" and seen["timeout"] == 3
    assert seen["env"]["LC_ALL"] == "C"     # the answers are recognised by their text


# ------------------------------------------------------------------- Windows

USB_DISK = {
    # device: (name, capabilities, parent) as Windows reports them
    1: ("USBSTOR\\DISK&VEN_X\\1", 0x10, 2),
    2: ("USB\\VID_0951&PID_1666\\1", 0x94, 3),
    3: ("USB\\VID_05E3&PID_0610\\1", 0x94, 0),      # a hub that could go too
}


class FakeWindows:
    def __init__(self, devices=USB_DISK, bus=eject.BUS_USB, removable=False, number=2, system=0):
        self.devices, self.bus, self.removable = devices, bus, removable
        self.numbers = {"stick": number, "windows": system}
        self.results = []
        self.ejected = []

    def volume(self, path):
        return {"K:\\": "stick", "C:\\": "windows"}.get(path, "")

    def disk_number(self, name):
        return self.numbers.get(name)

    def disk(self, number):
        return "interface", 1

    def connection(self, interface):
        return self.bus, self.removable

    def capabilities(self, device):
        return self.devices[device][1]

    def parent(self, device):
        return self.devices[device][2]

    def name(self, device):
        return self.devices[device][0]

    def request_eject(self, device):
        self.ejected.append(device)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


@pytest.fixture(autouse=True)
def system_drive(monkeypatch):
    monkeypatch.setenv("SystemDrive", "C:")


def test_windows_ejects_the_stick_and_not_its_disk_or_hub():
    assert eject._windows_device(FakeWindows(), "K:\\") == 2


def test_windows_ejects_a_device_with_several_functions_as_a_whole():
    devices = {1: ("USBSTOR\\DISK\\1", 0x10, 2), 2: ("USB\\VID_1&PID_2&MI_00\\1", 0x80, 3),
               3: ("USB\\VID_1&PID_2\\1", 0x94, 0)}
    assert eject._windows_device(FakeWindows(devices), "K:\\") == 3


def test_windows_ejects_an_sd_card_itself():
    devices = {1: ("SD\\DISK\\1", 0x84, 2), 2: ("PCI\\VEN_1\\1", 0x4, 0)}
    assert eject._windows_device(FakeWindows(devices, bus=eject.BUS_SD), "K:\\") == 1


def test_windows_never_goes_up_to_a_hub_or_a_controller():
    fixed = {1: ("USBSTOR\\DISK\\1", 0x10, 2), 2: ("USB\\VID_1&PID_2\\1", 0x80, 3),
             3: ("USB\\VID_3&PID_4\\HUB", 0x94, 0)}
    assert eject._windows_device(FakeWindows(fixed), "K:\\") is None
    card = {1: ("SD\\DISK\\1", 0x0, 2), 2: ("PCI\\VEN_1\\1", 0x4, 0)}
    assert eject._windows_device(FakeWindows(card, bus=eject.BUS_SD), "K:\\") is None


@pytest.mark.parametrize("api, path", [
    (FakeWindows(), "K:\\Managed_ISOs"),            # not the root of a volume
    (FakeWindows(number=0), "K:\\"),                # the disk Windows runs from
    (FakeWindows(system=None), "K:\\"),             # which one that is, is unknown
    (FakeWindows(number=None), "K:\\"),             # a share, or a spanned volume
    (FakeWindows(bus=17), "K:\\"),                  # an internal disk
])
def test_windows_refuses_everything_doubtful(api, path):
    assert eject._windows_device(api, path) is None


def test_windows_accepts_removable_media_on_another_bus():
    assert eject._windows_device(FakeWindows(bus=1, removable=True), "K:\\") == 2


@pytest.mark.parametrize("results, answer, tries", [
    ([(0, 0, "")], "", 1),
    ([(0x17, 5, "STORAGE\\VOLUME"), (0, 0, "")], "", 2),
    ([(0x17, 5, "STORAGE\\VOLUME")], eject.IN_USE, None),
    ([(0, 5, "STORAGE\\VOLUME")], eject.IN_USE, None),      # refused in spite of the code
    ([(0x17, 6, "USB\\VID")], eject.REFUSED, None),
    ([(0x33, 0, "")], eject.NOT_ALLOWED, 1),
])
def test_windows_answers(results, answer, tries):
    api = FakeWindows()
    api.results = list(results)
    assert eject._windows_eject(api, 2) == answer
    assert set(api.ejected) == {2}
    assert len(api.ejected) == tries if tries else len(api.ejected) > 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows device calls")
def test_the_system_disk_cannot_be_ejected(monkeypatch):
    """The real calls, up to the decision and on the system disk only."""
    def never(*_):
        raise AssertionError("asked Windows to eject something")

    monkeypatch.setattr(eject._WindowsDevices, "request_eject", never)
    monkeypatch.setattr(eject, "_runs_from", lambda path: False)
    root = os.path.splitdrive(os.environ["SystemRoot"])[0] + "\\"
    monkeypatch.setenv("SystemDrive", root[:2])
    api = eject._WindowsDevices()

    number = api.disk_number(api.volume(root))
    if number is None:
        pytest.skip("Windows is on something other than one plain disk")
    interface, device = api.disk(number)
    assert api.disk_number(interface) == number
    assert api.connection(interface)[0] != 0
    assert "\\" in api.name(device)
    assert api.parent(device)
    assert api.volume(os.environ["SystemRoot"]) == ""       # a folder, not a root

    assert not eject.can_eject(root)
    assert eject.eject(root) == eject.CANNOT


# --------------------------------------------------------------------- Linux

class Linux:
    """A kernel device tree and a mount table in a folder."""

    def __init__(self, root):
        self.tree, self.block = root / "devices", root / "block"
        self.table = root / "mountinfo"
        self.block.mkdir(parents=True)
        self.table.write_text("", encoding="utf-8")
        self.commands, self.answers = [], {}

    def add(self, where, number, partition="", removable="0", **files):
        folder = self.tree.joinpath(*where.split("/"))
        (folder / "holders").mkdir(parents=True)
        (folder / "dev").write_text(number + "\n")
        (folder / "removable").write_text(removable + "\n")
        if partition:
            (folder / "partition").write_text(partition)
            (folder / "removable").unlink()
        for name, text in files.items():
            (folder / name).write_text(text)
        os.symlink(folder, self.block / folder.name, target_is_directory=True)
        return folder

    def mount(self, number, point, source, root="/"):
        with open(self.table, "a", encoding="utf-8") as table:
            table.write(f"36 25 {number} {root} {point} rw,relatime shared:9 - exfat {source} rw\n")

    def run(self, command, timeout):
        action, name = command[1], os.path.basename(command[-1])
        self.commands.append((action, name))
        code, output = self.answers.get((action, name), (0, ""))
        if action == "unmount" and code == 0:
            lines = self.table.read_text(encoding="utf-8").splitlines(True)
            gone = next(line for line in lines if f"/dev/{name} " in line)
            lines.remove(gone)
            self.table.write_text("".join(lines), encoding="utf-8")
        return code, output


USB = "pci/usb2/2-1"
STICK = f"{USB}/2-1.0/host6/target6/block/sdb"


@pytest.fixture
def linux(tmp_path, monkeypatch):
    system = Linux(tmp_path)
    try:
        system.add("pci/nvme/nvme0n1", "259:0")
    except OSError:
        pytest.skip("needs the right to create symbolic links")
    system.add("pci/nvme/nvme0n1/nvme0n1p2", "259:2", partition="2")
    system.mount("259:2", "/", "/dev/nvme0n1p2")
    system.add(STICK, "8:16", removable="1")
    system.add(f"{STICK}/sdb1", "8:17", partition="1")
    system.add(f"{STICK}/sdb2", "8:18", partition="2")
    (system.tree / "pci/usb2/2-1/idVendor").write_text("0951")
    (system.tree / "pci/usb2/2-1/removable").write_text("removable")
    system.mount("8:17", "/media/me/My\\040Ventoy", "/dev/sdb1")

    monkeypatch.setattr(eject, "SYS_BLOCK", str(system.block))
    monkeypatch.setattr(eject, "MOUNTINFO_PATH", str(system.table))
    monkeypatch.setattr(eject, "_real", lambda path: path)
    monkeypatch.setattr(eject.shutil, "which", lambda name, path: name)
    monkeypatch.setattr(eject, "_run", system.run)
    return system


VENTOY = "/media/me/My Ventoy"


def test_linux_finds_the_disk_behind_a_partition(linux):
    assert eject._linux_disk(VENTOY) == "sdb"


def test_linux_finds_a_drive_without_partitions(linux):
    linux.add("pci/usb2/2-2/2-2.0/block/sdc", "8:32")
    (linux.tree / "pci/usb2/2-2/idVendor").write_text("0951")
    linux.mount("8:32", "/media/me/plain", "/dev/sdc")
    assert eject._linux_disk("/media/me/plain") == "sdc"


def test_linux_finds_the_disk_of_a_file_system_with_a_number_of_its_own(linux):
    linux.add(f"{STICK}/sdb3", "8:19", partition="3")
    linux.mount("0:45", "/media/me/btrfs", "/dev/sdb3")
    assert eject._linux_disk("/media/me/btrfs") == "sdb"


def test_linux_refuses_a_folder_that_is_not_a_volume_root(linux):
    assert eject._linux_disk(VENTOY + "/Managed_ISOs") is None
    linux.mount("8:17", "/media/me/isos", "/dev/sdb1", root="/Managed_ISOs")
    assert eject._linux_disk("/media/me/isos") is None


def test_linux_refuses_internal_disks(linux):
    linux.add("pci/ata1/host0/block/sda", "8:0")
    linux.add("pci/ata1/host0/block/sda/sda1", "8:1", partition="1")
    linux.mount("8:1", "/mnt/data", "/dev/sda1")
    assert eject._linux_disk("/mnt/data") is None
    assert eject._linux_disk("/") is None


@pytest.mark.parametrize("point", ["/", "/boot/efi", "/run/live/medium", "/cdrom"])
def test_linux_refuses_a_stick_the_system_runs_from(linux, point):
    linux.mount("8:18", point, "/dev/sdb2")
    assert eject._linux_disk(VENTOY) is None


def test_linux_refuses_a_stick_with_another_volume_on_top(linux):
    (linux.tree / f"{STICK}/sdb2/holders/dm-0").mkdir()
    assert eject._linux_disk(VENTOY) is None


def test_linux_refuses_without_udisks(linux, monkeypatch):
    monkeypatch.setattr(eject.shutil, "which", lambda name, path: None)
    assert eject._linux_disk(VENTOY) is None


@pytest.mark.parametrize("kind, expected", [("SD", "mmcblk0"), ("MMC", None)])
def test_linux_tells_an_sd_card_from_soldered_storage(linux, kind, expected):
    folder = linux.add("pci/mmc_host/mmc0/block/mmcblk0", "179:0")
    (folder / "device").mkdir()
    (folder / "device" / "type").write_text(kind + "\n")
    linux.add("pci/mmc_host/mmc0/block/mmcblk0/mmcblk0p1", "179:1", partition="1")
    linux.mount("179:1", "/media/me/card", "/dev/mmcblk0p1")
    assert eject._linux_disk("/media/me/card") == expected
    if expected:
        assert eject._linux_eject("mmcblk0", "/media/me/card") == ""
        assert linux.commands == [("unmount", "mmcblk0p1")]     # nothing to switch off


def test_linux_unmounts_every_partition_then_switches_off(linux):
    linux.mount("8:18", "/media/me/VTOYEFI", "/dev/sdb2")
    assert eject._linux_eject("sdb", VENTOY) == ""
    # The opened one last.
    assert linux.commands == [("unmount", "sdb2"), ("unmount", "sdb1"), ("power-off", "sdb")]


@pytest.mark.parametrize("busy", ["sdb1", "sdb2"])
def test_linux_can_try_again_whichever_partition_was_in_use(linux, busy):
    linux.mount("8:18", "/media/me/VTOYEFI", "/dev/sdb2")
    linux.answers[("unmount", busy)] = (1, BUSY)
    assert eject._linux_eject("sdb", VENTOY) == eject.IN_USE
    assert eject._linux_disk(VENTOY) == "sdb"       # still open in VEIM
    linux.answers.clear()
    assert eject._linux_eject("sdb", VENTOY) == ""
    assert linux.commands[-1] == ("power-off", "sdb")


def test_linux_gives_up_on_a_mount_that_stays(linux, monkeypatch):
    commands = []

    def run(command, timeout):
        commands.append(command)
        assert len(commands) < 5, "unmounts without end"
        return 0, ""

    monkeypatch.setattr(eject, "_run", run)
    assert eject._linux_eject("sdb", VENTOY) == eject.REFUSED


def test_linux_does_not_call_a_drive_released_that_was_mounted_again(linux, monkeypatch):
    def run(command, timeout):
        if command[1] == "power-off":
            linux.mount("8:17", "/media/me/My\\040Ventoy", "/dev/sdb1")
            return 1, "Error powering off drive"
        return linux.run(command, timeout)

    monkeypatch.setattr(eject, "_run", run)
    assert eject._linux_eject("sdb", VENTOY) == eject.IN_USE


def test_linux_leaves_a_built_in_reader_switched_on(linux):
    (linux.tree / USB / "removable").write_text("fixed")
    assert eject._linux_eject("sdb", VENTOY) == ""
    assert linux.commands == [("unmount", "sdb1")]


BUSY = "Error unmounting /dev/sdb1: GDBus.Error:org.freedesktop.UDisks2.Error.DeviceBusy: target is busy"


@pytest.mark.parametrize("action, name, result, answer", [
    ("unmount", "sdb1", (1, BUSY), eject.IN_USE),
    ("unmount", "sdb1", (None, ""), eject.STILL_WRITING),
    ("unmount", "sdb1", (1, "UDisks2.Error.NotAuthorizedCanObtain: Not authorized"), eject.NOT_ALLOWED),
    ("unmount", "sdb1", (1, "Error connecting to the udisks daemon"), eject.REFUSED),
    ("power-off", "sdb", (1, "Error opening /dev/sdb for fsync: Device or resource busy"),
     eject.NOT_SWITCHED_OFF),
    ("power-off", "sdb", (None, ""), eject.NOT_SWITCHED_OFF),
    # Everything is unmounted by then, and so safe to unplug.
    ("power-off", "sdb", (1, "UDisks2.Error.NotAuthorized: Not authorized"), ""),
    ("power-off", "sdb", (1, "No usb device"), ""),
    ("power-off", "sdb", (1, "A drive that is part of the same device is in use: busy"), ""),
])
def test_linux_answers(linux, action, name, result, answer):
    linux.answers[(action, name)] = result
    assert eject._linux_eject("sdb", VENTOY) == answer
    if action == "unmount":
        assert ("power-off", "sdb") not in linux.commands


def test_linux_never_forces_or_asks_for_a_password(linux, monkeypatch):
    commands = []
    monkeypatch.setattr(eject, "_run", lambda command, timeout: commands.append(command) or (0, ""))
    eject._udisks("unmount", "sdb1")
    assert commands == [["udisksctl", "unmount", "--no-user-interaction", "-b", "/dev/sdb1"]]


# --------------------------------------------------------------------- macOS

STICK_INFO = {"DeviceIdentifier": "disk4s1", "ParentWholeDisk": "disk4", "BusProtocol": "USB",
              "MountPoint": "/Volumes/Ventoy", "RemovableMedia": True}
ROOT_INFO = {"DeviceIdentifier": "disk3s1s1", "ParentWholeDisk": "disk3", "MountPoint": "/",
             "BusProtocol": "Apple Fabric", "RemovableMedia": False,
             "APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]}


@pytest.fixture
def macos(monkeypatch):
    info = {"/Volumes/Ventoy": dict(STICK_INFO), "/": dict(ROOT_INFO)}

    def run(command, timeout):
        assert command[:3] == [eject.DISKUTIL, "info", "-plist"]
        known = info.get(command[3])
        return (0, plistlib.dumps(known).decode()) if known else (1, "Could not find disk")

    monkeypatch.setattr(eject, "_run", run)
    monkeypatch.setattr(eject, "_real", lambda path: path)
    monkeypatch.setattr(eject.os.path, "ismount", lambda path: path in info)
    return info


def test_macos_finds_the_whole_disk(macos):
    assert eject._macos_disk("/Volumes/Ventoy") == "disk4"


def test_macos_looks_behind_an_apfs_container(macos):
    macos["/Volumes/Ventoy"].update(
        ParentWholeDisk="disk6", APFSPhysicalStores=[{"APFSPhysicalStore": "disk5s2"}])
    assert eject._macos_disk("/Volumes/Ventoy") == "disk5"


def test_macos_with_a_fusion_drive(macos):
    macos["/"]["APFSPhysicalStores"] = [{"APFSPhysicalStore": "disk0s2"}, {"APFSPhysicalStore": "disk1s2"}]
    assert eject._macos_disk("/Volumes/Ventoy") == "disk4"
    macos["/Volumes/Ventoy"]["ParentWholeDisk"] = "disk1"       # one of its two
    assert eject._macos_disk("/Volumes/Ventoy") is None
    macos["/Volumes/Ventoy"]["ParentWholeDisk"] = "disk4"
    macos["/"]["APFSPhysicalStores"][1] = {}        # the other half is unknown
    assert eject._macos_disk("/Volumes/Ventoy") is None


def test_macos_accepts_an_sd_card_in_the_built_in_slot(macos):
    macos["/Volumes/Ventoy"].update(BusProtocol="Secure Digital", RemovableMedia=False)
    assert eject._macos_disk("/Volumes/Ventoy") == "disk4"


@pytest.mark.parametrize("change", [
    {"BusProtocol": "Apple Fabric", "RemovableMedia": False},
    {"MountPoint": "/Volumes/Other"},
    {"ParentWholeDisk": "disk0"},                       # the disk the system is on
    {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk5s2"}, {"APFSPhysicalStore": "disk6s2"}]},
])
def test_macos_refuses_everything_doubtful(macos, change):
    macos["/Volumes/Ventoy"].update(change)
    assert eject._macos_disk("/Volumes/Ventoy") is None


def test_macos_refuses_folders_and_an_unknown_system_disk(macos):
    assert eject._macos_disk("/Volumes/Ventoy/Managed_ISOs") is None
    assert eject._macos_disk("/") is None
    del macos["/"]
    assert eject._macos_disk("/Volumes/Ventoy") is None


@pytest.mark.parametrize("result, answer", [
    ((0, "Disk disk4 ejected"), ""),
    ((1, "Unmount of disk4 failed: at least one volume could not be unmounted\n"
         "Unmount was dissented by PID 512 (/usr/bin/tail)"), eject.IN_USE),
    ((1, "Failed to find disk disk4"), eject.REFUSED),
    ((None, ""), eject.STILL_WRITING),
])
def test_macos_answers(monkeypatch, result, answer):
    commands = []
    monkeypatch.setattr(eject, "_run", lambda command, timeout: commands.append(command) or result)
    assert eject._macos_eject("disk4") == answer
    assert set(map(tuple, commands)) == {(eject.DISKUTIL, "eject", "disk4")}

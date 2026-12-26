"""Recognising Ventoy by the partition it adds.

The three readers are fed what each system answers; no disk of the computer
running the suite is asked.
"""
import os
import plistlib
import struct
import subprocess
from types import SimpleNamespace

import pytest

from src.core import disk_layout as dl
from src.core.disk_layout import Partition

# As they were before the suite's own fixture replaced them.
inspect, disks_of = dl.inspect, dl.disks_of

MIB = 1024 ** 2
STICK = 57_000 * MIB


# ------------------------------------------------------------------- the rule

@pytest.mark.parametrize("partitions, own, expected", [
    ([("1", 1 * MIB, STICK), ("2", STICK + MIB, 32 * MIB)], "1", True),
    # Installed with room left at the end for a partition of the user's.
    ([("1", 1 * MIB, STICK), ("2", STICK + MIB, 32 * MIB), ("3", STICK + 40 * MIB, 900 * MIB)],
     "1", True),
    # Numbered in another order than they lie in.
    ([("2", STICK + MIB, 32 * MIB), ("1", 1 * MIB, STICK)], "1", True),
    # The user's own partition behind it holds nothing Ventoy looks at.
    ([("1", 1 * MIB, STICK), ("2", STICK + MIB, 32 * MIB), ("3", STICK + 40 * MIB, 900 * MIB)],
     "3", False),
    ([("1", 1 * MIB, STICK)], "1", False),
    ([("1", 1 * MIB, STICK), ("2", STICK + MIB, 100 * MIB)], "1", False),
    # An EFI partition first, as on every system disk.
    ([("1", 1 * MIB, 32 * MIB), ("2", 40 * MIB, STICK)], "2", False),
    ([], "1", False),
])
def test_ventoy_is_a_32_mb_partition_right_after_the_data(partitions, own, expected):
    assert dl.is_ventoy_layout([Partition(*p) for p in partitions], own) is expected


# -------------------------------------------------------------------- Windows

def _layout(style, *entries):
    """DRIVE_LAYOUT_INFORMATION_EX with (start, length, number, type) entries."""
    raw = struct.pack("<II", style, len(entries)) + bytes(40)
    for start, length, number, kind in entries:
        entry = struct.pack("<i4xqqI", style, start, length, number) + bytes(4)
        raw += (entry + kind).ljust(dl.LAYOUT_ENTRY, b"\0")
    return raw


def test_a_windows_layout_is_read():
    mbr = _layout(0, (MIB, STICK, 1, b"\x07"), (STICK + MIB, 32 * MIB, 2, b"\xef"),
                  (0, 0, 0, b""), (0, 0, 0, b""))
    assert dl.parse_windows_layout(mbr) == [
        Partition("1", MIB, STICK), Partition("2", STICK + MIB, 32 * MIB)]
    assert dl.is_ventoy_layout(dl.parse_windows_layout(mbr), "1")


def test_a_reserved_partition_is_not_mistaken_for_ventoys():
    """Windows makes one of exactly this size on a small GPT disk."""
    gpt = _layout(1, (MIB, STICK, 1, b"\1" * 16), (STICK + MIB, 32 * MIB, 2, dl.MSR_TYPE))
    assert not dl.is_ventoy_layout(dl.parse_windows_layout(gpt), "1")


# ---------------------------------------------------------------------- Linux

@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    """A /sys/class/block of links into a device tree, as the kernel makes it."""
    links = tmp_path / "class"
    links.mkdir()
    labels = tmp_path / "by-label"
    labels.mkdir()
    monkeypatch.setattr(dl, "SYS_BLOCK", str(links))
    monkeypatch.setattr(dl, "BY_LABEL", str(labels))
    monkeypatch.setattr(dl.platform, "system", lambda: "Linux")
    # /dev is not made here: "/dev/sdb1" is sdb1 and nothing else.
    monkeypatch.setattr(dl, "_linux_name",
                        lambda device: os.path.basename(device)
                        if (links / os.path.basename(device)).exists() else
                        "sdb2" if (labels / os.path.basename(device)).exists() else "")

    def add(name, bus="pci0/usb2/2-1", disk="", **files):
        folder = tmp_path / "devices" / (f"{bus}/block/{disk}/{name}" if disk
                                         else f"{bus}/block/{name}")
        folder.mkdir(parents=True)
        for file, content in files.items():
            (folder / file).write_text(f"{content}\n")
        try:
            os.symlink(folder, links / name, target_is_directory=True)
        except OSError:
            pytest.skip("this system does not let the suite make links")
        return folder

    add.labels = labels
    return add


def _stick(sysfs, second=65536):
    (sysfs("sdb", removable=1) / "device").mkdir()
    sysfs("sdb1", disk="sdb", partition=1, start=2048, size=120_000_000)
    sysfs("sdb2", disk="sdb", partition=2, start=120_002_048, size=second)


def test_a_ventoy_stick_on_linux(sysfs):
    _stick(sysfs)
    facts = inspect("/run/media/ana/Stick", "/dev/sdb1")
    assert facts == dl.DiskFacts(frozenset({"sdb"}), True, True)
    assert inspect("/x", "/dev/sdb2").ventoy is False


def test_a_plain_stick_on_linux(sysfs):
    _stick(sysfs, second=2_000_000)
    assert inspect("/x", "/dev/sdb1").ventoy is False
    (sysfs.labels / dl.VTOYEFI_LABEL).write_text("")        # leads to sdb2
    assert inspect("/x", "/dev/sdb1").ventoy is True


def test_a_stick_without_partitions_on_linux(sysfs):
    (sysfs("sdc", removable=1) / "device").mkdir()
    assert inspect("/x", "/dev/sdc") == dl.DiskFacts(frozenset({"sdc"}), False, True)


def test_a_disk_under_encryption_is_found_but_proves_nothing(sysfs):
    (sysfs("nvme0n1", bus="pci0/nvme0", removable=0) / "device").mkdir()
    sysfs("nvme0n1p2", bus="pci0/nvme0", disk="nvme0n1", partition=2, start=2048, size=9_000_000)
    (sysfs("dm-0", bus="virtual") / "slaves" / "nvme0n1p2").mkdir(parents=True)

    assert inspect("/", "/dev/dm-0") == dl.DiskFacts(frozenset({"nvme0n1"}), None, False)
    assert disks_of("/", "/dev/dm-0") == {"nvme0n1"}


def test_what_is_no_device_is_unknown(sysfs):
    for device in ("overlay", "nas:/backup", ""):
        assert inspect("/x", device) == dl.DiskFacts()


# ---------------------------------------------------------------------- macOS

@pytest.fixture
def diskutil(monkeypatch, tmp_path):
    """diskutil's answer, how often it was asked, and the folder standing in
    for /Volumes."""
    answer = {"AllDisksAndPartitions": [
        {"DeviceIdentifier": "disk0", "Partitions": [
            {"DeviceIdentifier": "disk0s1", "Size": 500 * MIB, "VolumeName": "EFI"},
            {"DeviceIdentifier": "disk0s2", "Size": STICK}]},
        {"DeviceIdentifier": "disk3", "APFSVolumes": [{"DeviceIdentifier": "disk3s1"}],
         "Partitions": []},
        {"DeviceIdentifier": "disk4", "Partitions": [
            {"DeviceIdentifier": "disk4s1", "Size": STICK, "VolumeName": "Relabelled"},
            {"DeviceIdentifier": "disk4s2", "Size": 32 * MIB, "VolumeName": "VTOYEFI"}]},
        {"DeviceIdentifier": "disk5", "VolumeName": "PLAIN"},
    ]}
    asked = []

    def run(command, **kwargs):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, plistlib.dumps(answer))

    monkeypatch.setattr(dl.subprocess, "run", run)
    monkeypatch.setattr(dl.platform, "system", lambda: "Darwin")
    volumes = tmp_path / "Volumes"
    (volumes / "Relabelled").mkdir(parents=True)
    monkeypatch.setattr(dl, "VOLUMES", str(volumes))
    monkeypatch.setattr(dl, "_diskutil", dl._Diskutil())
    return SimpleNamespace(asked=asked, volumes=volumes)


def test_a_mac_is_asked_once_for_all_of_its_volumes(diskutil):
    for _ in range(3):
        assert inspect("/x", "/dev/disk4s1") == dl.DiskFacts(frozenset({"disk4"}), True, None)
        assert inspect("/x", "/dev/disk0s2").ventoy is False
        assert inspect("/x", "/dev/disk5").ventoy is False
        assert inspect("/x", "/dev/disk3s1s1") == dl.DiskFacts(frozenset({"disk3"}), None, None)

    assert len(diskutil.asked) == 1


def test_a_mac_is_asked_again_when_a_volume_comes_or_is_swapped(diskutil):
    inspect("/x", "/dev/disk4s1")
    (diskutil.volumes / "Second").mkdir()
    inspect("/x", "/dev/disk4s1")
    assert len(diskutil.asked) == 2

    # Another stick of the same name in its place: only the folder's date tells.
    dated = os.stat(diskutil.volumes).st_mtime_ns + 10 ** 9
    os.utime(diskutil.volumes, ns=(dated, dated))
    inspect("/x", "/dev/disk4s1")
    assert len(diskutil.asked) == 3


def test_a_diskutil_that_fails_is_asked_again_but_not_at_every_look(diskutil, monkeypatch):
    """Slow for a moment, it must not hide a stick for good; hanging for good,
    it must not hold the window up at every look."""
    now = [1000.0]
    monkeypatch.setattr(dl.time, "monotonic", lambda: now[0])
    answers, tried = dl.subprocess.run, []

    def hang(command, timeout, **kwargs):
        tried.append(timeout)
        raise subprocess.TimeoutExpired(command, timeout)
    monkeypatch.setattr(dl.subprocess, "run", hang)

    for _ in range(300):        # ten minutes of looking every other second
        assert inspect("/x", "/dev/disk4s1").ventoy is None
        assert inspect("/x", "/dev/disk5").ventoy is None
        now[0] += 2
    assert 5 <= len(tried) <= 8 and max(tried) <= 1

    monkeypatch.setattr(dl, "_diskutil", dl._Diskutil())
    inspect("/x", "/dev/disk4s1")
    monkeypatch.setattr(dl.subprocess, "run", answers)
    now[0] += dl.DISKUTIL_RETRY
    assert inspect("/x", "/dev/disk4s1").ventoy is True


def test_nothing_about_a_disk_is_ever_raised(monkeypatch):
    def fail(*_a):
        raise OSError("the disk was pulled")
    for system in ("Windows", "Linux", "Darwin"):
        monkeypatch.setattr(dl.platform, "system", lambda: system)
        for name in ("_inspect_windows", "_inspect_linux", "_inspect_macos",
                     "_linux_name", "_macos_disk"):
            monkeypatch.setattr(dl, name, fail)
        assert inspect("/x", "/dev/sdb1") == dl.DiskFacts()
        assert disks_of("/x", "/dev/sdb1") == frozenset()

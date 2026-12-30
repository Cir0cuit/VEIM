"""Inventory bookkeeping tests.

The dashboard renders one card per inventory entry, so any bookkeeping slip
here shows up directly as a wrong or duplicated card in the UI.
"""
import contextlib
import json
import time
import os

import pytest

from src.core import inventory
from src.core.inventory import InventoryItem, InventoryManager, UnmanagedImage
from src.core.definitions import identify
from src.core.ventoy_config import VentoyConfig


def adopt_all(inv):
    for candidate in inv.find_candidates():
        assert inv.adopt(candidate, candidate.filename) == ""


def test_untracked_iso_is_offered_not_adopted(drive_root, make_iso):
    """An ISO found on the drive is a candidate. Tracking it is the user's call."""
    make_iso("archlinux-2026.03.01-x86_64.iso", 4096)

    inv = InventoryManager(drive_root)

    assert inv.get_all_items() == []
    [candidate] = inv.find_candidates()
    assert (candidate.identity.key, candidate.identity.version) == ("arch", "2026.03.01")
    assert candidate.in_managed

    assert inv.adopt(candidate, "Arch Linux") == ""
    items = inv.get_all_items()
    assert len(items) == 1
    assert items[0].key == "arch"
    assert items[0].version == "2026.03.01"
    assert items[0].size_bytes == 4096
    assert inv.find_candidates() == []


def test_one_entry_per_file_when_flavor_id_differs(drive_root, make_iso):
    """Regression: the same ISO must never occupy two inventory slots.

    An adopted ISO takes its flavor_id from the filename. If a later
    add_or_update() supplies a different flavor_id for that same file, the
    naive implementation keys them separately and the dashboard draws two
    cards for one ISO - one of them with a bogus 0.0 MB size.
    """
    fname = make_iso("archlinux-2026.03.01-x86_64.iso", 4096)
    inv = InventoryManager(drive_root)
    adopt_all(inv)

    # Adoption filed it as flavor "standard"; now claim the same file under
    # a different flavor, the way a catalog download would.
    inv.add_or_update(
        key="arch",
        flavor_id="base",
        display_name="Arch Linux",
        version="2026.03.01",
        filename=fname,
        size_bytes=890 * 1024 * 1024,
    )

    items = inv.get_all_items()
    assert len(items) == 1, f"expected one entry for one ISO, got {[i.display_name for i in items]}"
    assert items[0].flavor_id == "base"
    assert items[0].size_bytes == 890 * 1024 * 1024


def test_replacing_version_deletes_old_iso(drive_root, make_iso):
    old = make_iso("archlinux-2026.03.01-x86_64.iso", 2048)
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.03.01", old, 2048)

    new = make_iso("archlinux-2026.09.01-x86_64.iso", 2048)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", new, 2048)

    assert not os.path.exists(os.path.join(drive_root, "Managed_ISOs", old))
    assert len(inv.get_all_items()) == 1
    assert inv.get_all_items()[0].version == "2026.09.01"


def test_missing_file_is_dropped_on_reload(drive_root, make_iso):
    fname = make_iso("debian-13.7.0-amd64-netinst.iso", 1024)
    inv = InventoryManager(drive_root)
    inv.add_or_update("debian", "netinst", "Debian", "13.7.0", fname, 1024)

    os.remove(os.path.join(drive_root, "Managed_ISOs", fname))

    reloaded = InventoryManager(drive_root)
    assert reloaded.get_all_items() == []


def test_size_is_backfilled_from_disk(drive_root, make_iso):
    fname = make_iso("alpine-standard-3.24.1-x86_64.iso", 7777)
    inv = InventoryManager(drive_root)
    inv.add_or_update("alpine", "standard", "Alpine Linux", "3.24.1", fname, size_bytes=0)

    reloaded = InventoryManager(drive_root)
    assert reloaded.get_all_items()[0].size_bytes == 7777


def test_roundtrip_preserves_fields():
    item = InventoryItem(
        key="fedora", flavor_id="kde", display_name="Fedora 44 KDE",
        version="44", filename="f.iso", size_bytes=123, sha256="abc", url="https://x",
    )
    assert InventoryItem.from_dict(item.to_dict()).to_dict() == item.to_dict()


def test_a_record_writes_the_keys_existing_drives_carry():
    """Drives in the field hold inventories written by every earlier release."""
    item = InventoryItem(key="arch", flavor_id="", display_name="Arch Linux",
                         version="2026.09.01", filename="a.iso")
    assert list(item.to_dict()) == ["key", "flavor_id", "display_name", "version",
                                    "filename", "size_bytes", "sha256", "url",
                                    "installed_at"]


def test_two_isos_of_one_distro_and_flavor_both_survive(drive_root, make_iso):
    """Regression: distinct ISOs that resolve to one key must not overwrite.

    Both of these are Fedora Workstation; the naive implementation keyed them
    identically and the first silently vanished from the drive listing.
    """
    make_iso("Fedora-Workstation-Live-44-1.7.x86_64.iso", 1024)
    make_iso("Fedora-Workstation-Live-x86_64-41-1.4.iso", 2048)

    inv = InventoryManager(drive_root)
    adopt_all(inv)

    # And across a restart, which used to collapse them again.
    inv = InventoryManager(drive_root)

    names = sorted(i.filename for i in inv.get_all_items())
    assert len(names) == 2, f"an ISO was dropped: {names}"


def test_removing_a_second_iso_of_the_same_distro_removes_that_one(drive_root, make_iso, managed_dir):
    """Regression: two ISOs can guess to the same distro and flavor, and the
    second is filed under a longer key. Removing it by distro and flavor found
    the first ISO instead, and deleted the wrong file."""
    first = make_iso("archlinux-2026.03.01-x86_64.iso")
    second = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    adopt_all(inv)
    by_file = {item.filename: ck for ck, item in inv.items.items()}
    assert len(by_file) == 2

    assert inv.remove_entry(by_file[second]) == ""

    assert not os.path.exists(os.path.join(managed_dir, second))
    assert os.path.exists(os.path.join(managed_dir, first)), "the other ISO was deleted"
    assert [i.filename for i in inv.get_all_items()] == [first]


def test_updating_a_second_iso_of_the_same_distro_replaces_that_one(drive_root, make_iso, managed_dir):
    """Regression: the update was recorded by distro and flavor, which is the
    first ISO's record - so the first ISO's file was deleted and the one that
    was actually updated kept its old file."""
    first = make_iso("archlinux-2026.03.01-x86_64.iso")
    second = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    adopt_all(inv)
    by_file = {item.filename: ck for ck, item in inv.items.items()}

    new = make_iso("archlinux-2026.10.01-x86_64.iso")
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.10.01", new, 1024,
                      ck=by_file[second])

    assert os.path.exists(os.path.join(managed_dir, first)), "the other ISO was deleted"
    assert not os.path.exists(os.path.join(managed_dir, second))
    assert inv.items[by_file[first]].filename == first
    assert inv.items[by_file[second]].filename == new
    assert len(inv.items) == 2


# ----------------------------------------------------------------- adoption

def test_customised_iso_is_never_a_candidate(drive_root, make_iso):
    """Regression: "clonezilla" in the name was enough to file a customised
    image as the official release, with the version "Live" - so it was always
    offered an update, and taking it overwrote the customisation."""
    make_iso("clonezilla-live-galaxybook-20260808.iso")
    make_iso("Win7_Pro_SP1_English_x64.iso")
    make_iso("netboot.xyz.iso")             # official, but names no version

    inv = InventoryManager(drive_root)

    assert inv.get_all_items() == []
    assert inv.find_candidates() == []
    assert len(inv.unmanaged_images()) == 3


def test_excluded_iso_is_not_offered_again(drive_root, make_iso):
    fname = make_iso("clonezilla-live-20260705-resolute-amd64.iso")
    inv = InventoryManager(drive_root)
    inv.set_excluded(fname, True)

    reloaded = InventoryManager(drive_root)
    assert reloaded.find_candidates() == []
    [kept] = reloaded.find_candidates(include_excluded=True)
    assert kept.excluded
    assert reloaded.get_all_items() == []

    reloaded.set_excluded(fname, False)
    assert [c.filename for c in InventoryManager(drive_root).find_candidates()] == [fname]


def test_adopting_from_the_drive_root_moves_the_iso(drive_root, managed_dir):
    fname = "debian-13.4.0-amd64-netinst.iso"
    for name in (fname, "my-remaster.iso"):
        with open(os.path.join(drive_root, name), "wb") as fh:
            fh.write(b"iso")
    inv = InventoryManager(drive_root)

    [candidate] = inv.find_candidates()
    assert not candidate.in_managed
    assert inv.adopt(candidate, "Debian Netinst") == ""

    assert os.path.exists(os.path.join(managed_dir, fname))
    assert not os.path.exists(os.path.join(drive_root, fname))
    assert os.path.exists(os.path.join(drive_root, "my-remaster.iso")), "an unrecognised ISO was touched"
    assert inv.get_item("debian", "netinst").version == "13.4.0"


def test_inventory_from_an_older_version_is_cleaned_up_on_load(drive_root, make_iso, managed_dir):
    """What the old adopt-everything sweep wrote: a customised image filed as
    Clonezilla, an ISO nothing can update, and a real one with a placeholder
    version. Only the last belongs in the list - with its real version."""
    def record(key, flavor, version, filename, url=""):
        return dict(key=key, flavor_id=flavor, display_name=filename, version=version,
                    filename=make_iso(filename), url=url)

    records = {
        "clonezilla::alternative": record("clonezilla", "alternative", "Live",
                                          "clonezilla-live-galaxybook-20260808.iso"),
        "custom::default": record("custom", "default", "Manual", "Win7_Pro_SP1_English_x64.iso"),
        "zorin::core": record("zorin", "core", "Latest", "Zorin-OS-18-Core-64-bit-r3.iso"),
        # Downloaded by VEIM: kept whatever it is called.
        "netboot::standard": record("netboot", "standard", "3.0.3", "netboot.xyz.iso",
                                    url="https://example.invalid/netboot.xyz.iso"),
        # Filed as "custom" before, but it is a Grml: offered, not silently kept.
        "custom::default::grml-full-2026.04-amd64": record(
            "custom", "default", "Manual", "grml-full-2026.04-amd64.iso"),
    }
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump(records, fh)

    inv = InventoryManager(drive_root)

    assert sorted(inv.items) == ["netboot::standard", "zorin::core"]
    assert inv.items["zorin::core"].version == "18.0 r3"
    assert [c.filename for c in inv.find_candidates()] == ["grml-full-2026.04-amd64.iso"]
    # Nothing on the drive was touched.
    assert len(os.listdir(managed_dir)) == 6


# ------------------------------------------------- where Ventoy looks

def test_the_search_root_veim_used_to_write_is_removed_on_opening(drive_root, managed_dir):
    """VEIM before 1.2 confined Ventoy to Managed_ISOs, hiding every image
    anywhere else on the stick. Opening the drive undoes that and nothing else."""
    _ventoy_json(drive_root,
                 control=[{"VTOY_DEFAULT_SEARCH_ROOT": "/Managed_ISOs"},
                          {"VTOY_MENU_TIMEOUT": "10"}],
                 password={"bootpwd": "txt#secret"})

    InventoryManager(drive_root)

    data = json.load(open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8"))
    assert data["control"] == [{"VTOY_MENU_TIMEOUT": "10"}]
    assert data["password"] == {"bootpwd": "txt#secret"}


def test_a_search_root_the_user_chose_stays_and_is_where_images_are_listed(
        drive_root, managed_dir):
    _ventoy_json(drive_root, control=[{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}])
    _put(drive_root, "ISO/win.iso")
    _put(drive_root, "elsewhere.iso")

    inv = InventoryManager(drive_root)

    assert inv.ventoy_config.search_root() == "/ISO"
    assert [i.ventoy_path for i in inv.unmanaged_images()] == ["/ISO/win.iso"]


def test_veim_never_restricts_the_search(drive_root, make_iso):
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                      make_iso("archlinux-2026.09.01-x86_64.iso"), url="https://example.invalid/a.iso")

    data = json.load(open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8"))
    assert "control" not in data
    assert VentoyConfig(drive_root).search_root() == ""


def test_a_fedora_spin_installed_before_the_split_keeps_working(drive_root, make_iso, managed_dir):
    """Fedora became four catalog entries. A Cinnamon spin recorded under
    "fedora" has to follow its flavor to "fedora_spins", or its row could no
    longer be checked - the Fedora entry has no such flavor any more."""

    fname = make_iso("Fedora-Cinnamon-Live-44-1.7.x86_64.iso")
    kde = make_iso("Fedora-KDE-Desktop-Live-44-1.7.x86_64.iso")
    records = {
        "fedora::cinnamon": dict(key="fedora", flavor_id="cinnamon", display_name="Fedora Cinnamon",
                                 version="44", filename=fname, url="https://example.invalid/c.iso"),
        "fedora::kde": dict(key="fedora", flavor_id="kde", display_name="Fedora KDE",
                            version="44", filename=kde),
    }
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump(records, fh)

    inv = InventoryManager(drive_root)

    assert sorted(inv.items) == ["fedora::kde", "fedora_spins::cinnamon"]
    assert inv.items["fedora_spins::cinnamon"].key == "fedora_spins"


# ------------------------------------------------ images VEIM does not manage


def _put(folder, relpath, size=16):
    full = os.path.join(folder, *relpath.split("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as fh:
        fh.write(b"\0" * size)
    return full


def _ventoy_json(drive_root, **data):
    os.makedirs(os.path.join(drive_root, "ventoy"), exist_ok=True)
    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def test_walk_finds_what_ventoy_lists(managed_dir):
    for rel in ("top.iso", "a/win.WIM", "a/b/disk.vhd.vtoy", "a/b/c/deep.efi",
                "notes.txt", "a/b/half.iso.part"):
        _put(managed_dir, rel)
    _put(managed_dir, "skipped/hidden.iso")
    _put(managed_dir, "skipped/.ventoyignore")
    _put(managed_dir, "a/b/ign/nested/x.iso")
    _put(managed_dir, "a/b/ign/.ventoyignore")

    walk = InventoryManager._walk_images
    assert walk(managed_dir, None) == ["a/b/c/deep.efi", "a/b/disk.vhd.vtoy",
                                       "a/win.WIM", "top.iso"]
    assert walk(managed_dir, 0) == ["top.iso"]
    assert walk(managed_dir, 1) == ["a/win.WIM", "top.iso"]


def test_walk_skips_what_ventoy_skips(drive_root):
    """As Ventoy's ventoy_cmd.c does: a .ventoyignore matched by prefix and
    only below the search root, trash folders compared case and all, and the
    helpers of its WIM and VHD plugins."""
    for rel in ("top.iso", ".ventoyignore",                # not below the root
                "notepad/x.iso", "notepad/.ventoyignore.txt",
                "$RECYCLE.BIN/S-1-5-21/$R1.iso", ".Trashes/501/a.iso",
                ".trash-0/files/b.iso", ".Trash-1000/files/listed.iso",
                "ventoy/ventoy_wimboot.img", "ventoy/ventoy_vhdboot.img", "ventoy/mine.img"):
        _put(drive_root, rel)

    walk = InventoryManager._walk_images
    assert walk(drive_root) == [".Trash-1000/files/listed.iso", "top.iso", "ventoy/mine.img"]
    assert "$RECYCLE.BIN/S-1-5-21/$R1.iso" in walk(drive_root, skip_trash=False)


def test_walk_of_a_missing_folder_finds_nothing(drive_root):
    assert InventoryManager._walk_images(os.path.join(drive_root, "nope"), None) == []


def test_unmanaged_images_lists_what_ventoy_boots_and_veim_does_not_track(drive_root, managed_dir, make_iso):
    tracked = make_iso("archlinux-2026.09.01-x86_64.iso", 100)
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", tracked, 100,
                      url="https://example.invalid/a.iso")
    _put(managed_dir, "debian-13.4.0-amd64-netinst.iso", 30)
    _put(drive_root, "tools/shellx64.efi", 20)
    _put(drive_root, "Win7_Pro_SP1_English_x64.iso")
    _put(managed_dir, "old/" + tracked)            # same name, different file: untracked
    _put(drive_root, "deep/er/clonezilla-live-20260705-resolute-amd64.iso")
    _put(drive_root, "ignored/.ventoyignore")
    _put(drive_root, "ignored/skipped.iso")
    inv.set_excluded("clonezilla-live-20260705-resolute-amd64.iso", True)
    VentoyConfig(drive_root).set_alias("/tools/shellx64.efi", "Shell")

    images = {i.ventoy_path: i for i in InventoryManager(drive_root).unmanaged_images()}

    assert sorted(images) == [
        "/Managed_ISOs/debian-13.4.0-amd64-netinst.iso",
        "/Managed_ISOs/old/" + tracked,
        "/Win7_Pro_SP1_English_x64.iso",
        "/deep/er/clonezilla-live-20260705-resolute-amd64.iso",
        "/tools/shellx64.efi",
    ]
    deb = images["/Managed_ISOs/debian-13.4.0-amd64-netinst.iso"]
    assert (deb.identity.key, deb.size_bytes, deb.excluded, deb.kind) == \
        ("debian", 30, False, "ISO image")
    efi = images["/tools/shellx64.efi"]
    assert (efi.path, efi.filename, efi.alias, efi.kind, efi.identity) == \
        ("tools/shellx64.efi", "shellx64.efi", "Shell", "EFI application", None)
    deep = images["/deep/er/clonezilla-live-20260705-resolute-amd64.iso"]
    assert deep.excluded and deep.identity.key == "clonezilla"


@pytest.mark.parametrize("level, listed", [
    ("0", ["top.iso"]),
    ("1", ["Managed_ISOs/mine.iso", "top.iso"]),
    ("2", ["Managed_ISOs/mine.iso", "Managed_ISOs/sub/deep.iso", "top.iso"]),
])
def test_unmanaged_images_honour_the_search_level(drive_root, managed_dir, level, listed):
    """Counted from the drive root, where Ventoy starts."""
    _put(drive_root, "top.iso")
    _put(managed_dir, "mine.iso")
    _put(managed_dir, "sub/deep.iso")
    _ventoy_json(drive_root, control=[{"VTOY_MAX_SEARCH_LEVEL": level}])
    assert [i.path for i in InventoryManager(drive_root).unmanaged_images()] == listed


@pytest.mark.parametrize("name, kind", [
    ("a.iso", "ISO image"), ("a.wim", "Windows image"), ("a.img", "disk image"),
    ("a.vhdx", "virtual disk"), ("a.vhd.vtoy", "virtual disk"), ("A.EFI", "EFI application"),
])
def test_kind(name, kind):
    assert UnmanagedImage(name, 0, None, False, "").kind == kind


def _only(inv, path):
    [image] = [i for i in inv.unmanaged_images() if i.ventoy_path == path]
    return image


def test_delete_image_removes_the_file_and_its_alias(drive_root, managed_dir):
    full = _put(managed_dir, "sub/mine.img")
    inv = InventoryManager(drive_root)
    inv.set_image_alias(_only(inv, "/Managed_ISOs/sub/mine.img"), "Mine")

    assert inv.delete_image(_only(inv, "/Managed_ISOs/sub/mine.img")) == ""

    assert not os.path.exists(full)
    assert VentoyConfig(drive_root).data["menu_alias"] == []


def test_delete_of_a_vanished_image_reports_it(drive_root, managed_dir):
    inv = InventoryManager(drive_root)
    assert inv.delete_image(UnmanagedImage("gone.iso", 0, None, False, ""))


def test_a_managed_iso_is_named_for_what_it_is_and_renamed_by_updates(
        drive_root, managed_dir, make_iso):
    old = make_iso("archlinux-2026.03.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.03.01", old,
                      url="https://example.invalid/a.iso")
    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/" + old) == "Arch Linux 2026.03.01"

    new = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", new,
                      url="https://example.invalid/a.iso")
    cfg = VentoyConfig(drive_root)
    assert cfg.alias_for("/Managed_ISOs/" + new) == "Arch Linux 2026.09.01"
    assert cfg.alias_for("/Managed_ISOs/" + old) == ""


def test_a_record_with_an_alias_from_a_development_build_loads(
        drive_root, managed_dir, make_iso):
    named = make_iso("debian-13.4.0-amd64-netinst.iso")
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump({"debian::netinst": dict(key="debian", flavor_id="netinst",
                                           display_name="Debian Netinst", version="13.4.0",
                                           filename=named, url="https://x", alias="Mine")}, fh)

    inv = InventoryManager(drive_root)
    inv.save()

    assert list(inv.items) == ["debian::netinst"]
    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/" + named) == "Debian Netinst 13.4.0"


def test_adopting_from_a_subfolder_moves_it_up_and_names_it(drive_root, managed_dir):
    fname = "debian-13.4.0-amd64-netinst.iso"
    _put(managed_dir, "isos/" + fname, 64)
    inv = InventoryManager(drive_root)
    inv.set_image_alias(_only(inv, "/Managed_ISOs/isos/" + fname), "My Debian")

    assert inv.adopt(_only(inv, "/Managed_ISOs/isos/" + fname), "Debian Netinst") == ""

    assert os.path.getsize(os.path.join(managed_dir, fname)) == 64
    assert not os.path.exists(os.path.join(managed_dir, "isos", fname))
    item = InventoryManager(drive_root).get_item("debian", "netinst")
    assert (item.display_name, item.version) == ("Debian Netinst", "13.4.0")
    cfg = VentoyConfig(drive_root)
    assert cfg.alias_for("/Managed_ISOs/" + fname) == "Debian Netinst 13.4.0"
    assert cfg.alias_for("/Managed_ISOs/isos/" + fname) == ""
    assert inv.unmanaged_images() == []


def test_adopting_from_a_subfolder_never_overwrites(drive_root, managed_dir):
    fname = "debian-13.4.0-amd64-netinst.iso"
    _put(managed_dir, "isos/" + fname, 64)
    _put(managed_dir, fname, 8)                 # a different file of the same name
    inv = InventoryManager(drive_root)
    inv.set_excluded(fname, True)               # not taken in by its top-level twin
    image = _only(inv, "/Managed_ISOs/isos/" + fname)

    assert inv.adopt(image, "Debian Netinst")

    assert inv.get_all_items() == []
    assert os.path.getsize(os.path.join(managed_dir, "isos", fname)) == 64
    assert os.path.getsize(os.path.join(managed_dir, fname)) == 8


def test_unknown_images_are_not_adoptable(drive_root):
    inv = InventoryManager(drive_root)
    _put(drive_root, "Managed_ISOs/custom.iso")
    [image] = inv.unmanaged_images()
    assert inv.adopt(image, "x")
    assert inv.get_all_items() == []


def test_any_bootable_file_is_seen_in_the_root(drive_root, make_iso):
    """Ventoy boots EFI applications and disk images as well as ISOs."""
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                      make_iso("archlinux-2026.09.01-x86_64.iso"), url="https://example.invalid/a.iso")
    for name in ("shellx64.efi", "win.vhdx", "readme.txt", "memtest86plus-8.10-x86_64.iso"):
        _put(drive_root, name)

    assert sorted(i.path for i in inv.unmanaged_images()) == [
        "memtest86plus-8.10-x86_64.iso", "shellx64.efi", "win.vhdx"]
    assert [c.filename for c in inv.find_candidates()] == ["memtest86plus-8.10-x86_64.iso"]


def test_adopting_replaces_a_name_chosen_before_with_the_automatic_one(
        drive_root, managed_dir, make_iso):
    fname = make_iso("debian-13.4.0-amd64-netinst.iso")
    inv = InventoryManager(drive_root)
    inv.set_image_alias(_only(inv, "/Managed_ISOs/" + fname), "My Debian")

    [candidate] = inv.find_candidates()
    assert inv.adopt(candidate, "Debian Netinst") == ""

    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/" + fname) == "Debian Netinst 13.4.0"


def test_adopting_from_the_root_leaves_no_name_behind(drive_root, managed_dir):
    fname = "debian-13.4.0-amd64-netinst.iso"
    _put(drive_root, fname)
    _ventoy_json(drive_root, menu_alias=[{"image": "/" + fname, "alias": "Root Debian"}])
    inv = InventoryManager(drive_root)

    [candidate] = inv.find_candidates()
    assert inv.adopt(candidate, "Debian Netinst") == ""

    cfg = VentoyConfig(drive_root)
    assert cfg.alias_for("/Managed_ISOs/" + fname) == "Debian Netinst 13.4.0"
    assert cfg.alias_for("/" + fname) == ""


@pytest.mark.parametrize("control, ok", [
    ([], True),
    ([{"VTOY_MAX_SEARCH_LEVEL": "1"}], True),
    ([{"VTOY_MAX_SEARCH_LEVEL": "0"}], False),
    ([{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}], False),
    ([{"VTOY_DEFAULT_SEARCH_ROOT": "/Managed_ISOs/"}, {"VTOY_MAX_SEARCH_LEVEL": "0"}], True),
])
def test_nothing_is_adopted_into_a_folder_the_boot_menu_does_not_list(
        drive_root, managed_dir, control, ok):
    """Moving it into Managed_ISOs would take it out of the menu, quietly."""
    _put(drive_root, "ISO/debian-13.4.0-amd64-netinst.iso")
    _put(drive_root, "debian-13.4.0-amd64-netinst.iso")
    _ventoy_json(drive_root, control=control)
    inv = InventoryManager(drive_root)

    assert inv.managed_in_menu() == ok
    if not ok:
        image = UnmanagedImage("ISO/debian-13.4.0-amd64-netinst.iso", 1,
                               identify("debian-13.4.0-amd64-netinst.iso"), False, "")
        assert "boot menu" in inv.adopt(image, "Debian Netinst")
        assert os.path.exists(os.path.join(drive_root, "ISO", "debian-13.4.0-amd64-netinst.iso"))
        assert inv.items == {}


def test_a_tracked_iso_renamed_only_in_case_is_not_unmanaged(drive_root, managed_dir, make_iso):
    fname = make_iso("ubuntu-24.04.2-desktop-amd64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("ubuntu", "desktop", "Ubuntu", "24.04.2", fname, url="https://x/y.iso")
    os.rename(os.path.join(managed_dir, fname), os.path.join(managed_dir, "tmp.iso"))
    os.rename(os.path.join(managed_dir, "tmp.iso"), os.path.join(managed_dir, fname.upper()))

    inv = InventoryManager(drive_root)
    if not inv.items:
        pytest.skip("case-sensitive filesystem: the record no longer finds its file")
    assert inv.unmanaged_images() == []
    assert inv.find_candidates() == []


def test_a_file_tracked_meanwhile_is_neither_deleted_nor_adopted_again(drive_root, managed_dir, make_iso):
    fname = make_iso("ubuntu-24.04.2-desktop-amd64.iso")
    inv = InventoryManager(drive_root)
    stale = _only(inv, "/Managed_ISOs/" + fname)
    # A download lands on that name while a dialog about it is open.
    inv.add_or_update("ubuntu", "desktop", "Ubuntu", "24.04.2", fname, url="https://x/y.iso")

    assert inv.delete_image(stale)
    assert inv.adopt(stale, "Ubuntu")
    assert os.path.exists(os.path.join(managed_dir, fname))
    assert len(inv.items) == 1


@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")
@pytest.mark.parametrize("isjunction", ["os.path.isjunction", "before Python 3.12"])
def test_walk_does_not_follow_a_junction(managed_dir, tmp_path_factory, monkeypatch, isjunction):
    """Regression: on Python 3.10 there is no os.path.isjunction, islink does
    not see a junction, and the walk went through one off the drive."""
    import subprocess
    if isjunction == "before Python 3.12":
        monkeypatch.delattr(os.path, "isjunction", raising=False)
    outside = str(tmp_path_factory.mktemp("elsewhere"))
    _put(outside, "not-on-the-drive.iso")
    link = os.path.join(managed_dir, "link")
    if subprocess.run(["cmd", "/c", "mklink", "/J", link, outside],
                      capture_output=True).returncode:
        pytest.skip("could not create a junction")

    assert InventoryManager._walk_images(managed_dir) == []


# ------------------------------------------- Managed_ISOs holds only VEIM's

# Files a test has just written look as if they were still arriving.
_LATER = time.time() + 3600


def _names_for_catalog(image):
    return {"debian": "Debian Netinst", "grml": "Grml Full"}.get(image.identity.key)


def test_a_drive_from_an_earlier_version_is_sorted_out(drive_root, managed_dir, make_iso):
    """Earlier versions kept everything in Managed_ISOs. Now what VEIM can
    update is adopted where it lies, and the rest goes to the drive root."""
    tracked = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", tracked,
                      url="https://example.invalid/a.iso")
    make_iso("debian-13.4.0-amd64-netinst.iso")
    make_iso("clonezilla-live-20260705-resolute-amd64.iso")
    inv.set_excluded("clonezilla-live-20260705-resolute-amd64.iso", True)
    make_iso("custom.iso")
    _put(drive_root, "custom.iso", 3)                    # the root has one already
    make_iso("memtest86plus-8.10-x86_64.iso")            # recognised, edition not offered
    _put(managed_dir, "readme.txt")
    _put(managed_dir, "tools/shellx64.efi")
    _put(managed_dir, "isos/grml-full-2026.09-amd64.iso", 77)
    _put(managed_dir, "ubuntu-24.04.2-desktop-amd64.iso.part")
    VentoyConfig(drive_root).set_alias("/Managed_ISOs/tools/shellx64.efi", "Shell")

    done = {d.name: d for d in inv.tidy_managed(_names_for_catalog, now=_LATER)}

    assert {n for n, d in done.items() if d.outcome == "adopted"} == {
        "debian-13.4.0-amd64-netinst.iso", "isos/grml-full-2026.09-amd64.iso"}
    assert done["custom.iso"].detail == "/custom (2).iso"
    assert "not recognised" in done["custom.iso"].reason
    assert "leave it alone" in done["clonezilla-live-20260705-resolute-amd64.iso"].reason
    assert "no longer offers" in done["memtest86plus-8.10-x86_64.iso"].reason
    assert done["readme.txt"].reason == "not a bootable image"
    assert done["tools"].detail == "/tools"
    assert all(d.outcome != "stayed" for d in done.values())

    assert sorted(os.listdir(managed_dir), key=str.lower) == [
        tracked, "debian-13.4.0-amd64-netinst.iso", "grml-full-2026.09-amd64.iso",
        "ubuntu-24.04.2-desktop-amd64.iso.part", "veim_inventory.json"]
    assert os.path.getsize(os.path.join(drive_root, "custom.iso")) == 3
    assert os.path.exists(os.path.join(drive_root, "tools", "shellx64.efi"))
    assert VentoyConfig(drive_root).alias_for("/tools/shellx64.efi") == "Shell"
    reloaded = InventoryManager(drive_root)
    assert sorted(reloaded.items) == ["arch::standard", "debian::netinst", "grml::full"]
    assert reloaded.tidy_managed(_names_for_catalog, now=_LATER) == [], "a second pass has nothing to do"


def test_tidying_leaves_a_download_in_flight_alone(drive_root, managed_dir, make_iso):
    make_iso("debian-13.4.0-amd64-netinst.iso")      # just written, not yet recorded
    inv = InventoryManager(drive_root)

    assert inv.tidy_managed(_names_for_catalog, busy={"debian-13.4.0-amd64-netinst.iso"},
                             now=_LATER) == []
    assert inv.items == {}


def test_keeping_the_file_moves_it_to_the_drive_root(drive_root, managed_dir, make_iso):
    fname = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", fname,
                      url="https://example.invalid/a.iso")

    assert inv.release("arch::standard", exclude=True) == "/" + fname

    assert os.path.exists(os.path.join(drive_root, fname))
    assert not os.path.exists(os.path.join(managed_dir, fname))
    assert [i.ventoy_path for i in inv.unmanaged_images()] == ["/" + fname]


def test_an_image_of_an_edition_being_downloaded_waits(drive_root, managed_dir, make_iso):
    """Adopted now, it would be taken for the release the download replaces -
    and deleted when the download lands."""
    make_iso("ubuntu-26.10-desktop-amd64.iso")
    inv = InventoryManager(drive_root)

    assert inv.tidy_managed(_names_for_catalog, busy_editions={("ubuntu", "desktop")},
                            now=_LATER) == []
    assert os.path.exists(os.path.join(managed_dir, "ubuntu-26.10-desktop-amd64.iso"))


def test_an_unreadable_inventory_stops_everything(drive_root, managed_dir, make_iso):
    make_iso("debian-13.4.0-amd64-netinst.iso")
    make_iso("custom.iso")
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        fh.write('{"arch::standard": {"key": "ar')          # pulled out mid-write
    inv = InventoryManager(drive_root)

    assert inv.unreadable
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    inv.save()
    with open(os.path.join(managed_dir, "veim_inventory.json"), encoding="utf-8") as fh:
        assert fh.read().startswith('{"arch::')
    assert os.path.exists(os.path.join(managed_dir, "custom.iso"))


def test_tidying_reads_the_inventory_as_it_is_now(drive_root, managed_dir, make_iso):
    """Another window, or another stick under the same letter, may have
    recorded files since this one was opened."""
    inv = InventoryManager(drive_root)
    other = InventoryManager(drive_root)
    fname = make_iso("ubuntu_desktop.iso")                 # no identity rule
    other.add_or_update("ubuntu", "desktop", "Ubuntu Desktop", "26.04", fname,
                        url="https://example.invalid/u.iso")

    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert os.path.exists(os.path.join(managed_dir, fname))


@pytest.mark.parametrize("arriving", ["sibling", "empty", "fresh"])
def test_a_file_still_arriving_is_left_alone(drive_root, managed_dir, arriving):
    path = _put(managed_dir, "custom.iso", 0 if arriving == "empty" else 16)
    if arriving == "sibling":
        _put(managed_dir, "custom.iso.crdownload")
    now = time.time() + 5 if arriving == "fresh" else _LATER

    assert InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=now) == []
    assert os.path.exists(path)


def test_os_litter_and_a_managed_images_vcfg_stay(drive_root, managed_dir, make_iso):
    fname = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", fname,
                      url="https://example.invalid/a.iso")
    for name in ("Thumbs.db", ".DS_Store", "desktop.ini", "._custom.iso", fname + ".vcfg"):
        _put(managed_dir, name)

    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []


def test_an_image_moved_out_takes_its_vcfg_and_its_plugin_entries(drive_root, managed_dir):
    _put(managed_dir, "custom.iso")
    _put(managed_dir, "custom.iso.vcfg")
    _ventoy_json(drive_root, persistence=[{"image": "/Managed_ISOs/custom.iso",
                                            "backend": "/persistence.dat"}],
                 menu_alias=[{"image": "/Managed_ISOs/custom.iso", "alias": "Mine"}])

    [done] = InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=_LATER)

    assert (done.name, done.detail) == ("custom.iso", "/custom.iso")
    assert os.path.exists(os.path.join(drive_root, "custom.iso.vcfg"))
    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    assert data["persistence"] == [{"image": "/custom.iso", "backend": "/persistence.dat"}]
    assert data["menu_alias"] == [{"image": "/custom.iso", "alias": "Mine"}]


def test_a_folder_moved_out_says_why_what_was_inside_was_not_adopted(drive_root, managed_dir):
    _put(managed_dir, "old/debian-13.4.0-amd64-netinst.iso")
    InventoryManager(drive_root).set_excluded("debian-13.4.0-amd64-netinst.iso", True)

    [done] = InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=_LATER)

    assert done.name == "old" and done.outcome == "moved"
    assert "debian-13.4.0-amd64-netinst.iso: you chose to leave it alone" in done.reason


def test_a_released_iso_loses_the_name_veim_gave_it(drive_root, managed_dir, make_iso):
    fname = make_iso("archlinux-2026.09.01-x86_64.iso")
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01", fname,
                      url="https://example.invalid/a.iso")

    inv.release("arch::standard", exclude=True)

    cfg = VentoyConfig(drive_root)
    assert cfg.alias_for("/" + fname) == "" and cfg.alias_for("/Managed_ISOs/" + fname) == ""


def test_saving_leaves_no_temporary_file(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                      make_iso("archlinux-2026.09.01-x86_64.iso"), url="https://x/a.iso")
    assert not [n for n in os.listdir(managed_dir) if n.endswith(".tmp")]
    assert not [n for n in os.listdir(os.path.join(drive_root, "ventoy")) if n.endswith(".tmp")]


def test_a_recipe_writing_versions_differently_offers_no_update_to_the_same_file(
        drive_root, managed_dir, make_iso):
    """elementary went from "8.1" to "8.1 (20260219)"; a row VEIM downloaded
    under the old form must read as the release it is, not as out of date."""
    fname = make_iso("elementaryos-8.1-stable-amd64.20260219.iso")
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump({"elementary::stable": dict(
            key="elementary", flavor_id="stable", display_name="elementary OS Stable",
            version="8.1", filename=fname, url="https://example.invalid/e.iso")}, fh)

    item = InventoryManager(drive_root).items["elementary::stable"]

    assert item.version == identify(fname).version != "8.1"


# ------------------------------------------------- definitions older than the drive's

NEWER_DEFS = "2026.09.01.120000"
OLDER_DEFS = "2026.06.01.120000"


@pytest.fixture
def definitions_at(monkeypatch):
    """Pretend the definitions in use are of a given version."""
    from dataclasses import replace
    from src.core import definitions

    def use(version):
        monkeypatch.setattr(definitions, "_loaded", replace(definitions.get(), version=version))
    return use


def _recorded_definitions(managed_dir):
    with open(os.path.join(managed_dir, "veim_inventory.json"), encoding="utf-8") as fh:
        return json.load(fh).get("_definitions")


def test_the_inventory_records_the_definitions_that_sorted_the_drive(
        drive_root, managed_dir, make_iso, definitions_at):
    definitions_at(NEWER_DEFS)
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                      make_iso("archlinux-2026.09.01-x86_64.iso"), url="https://example.invalid/a.iso")

    assert _recorded_definitions(managed_dir) == NEWER_DEFS


def test_older_definitions_let_go_of_nothing_newer_ones_took_in(
        drive_root, managed_dir, make_iso, definitions_at):
    """A VEIM on older definitions - its bundled copy, a withdrawn release,
    another computer - may not recognise what newer ones adopted. It must not
    take that for something to drop, nor move anything out of Managed_ISOs."""
    definitions_at(NEWER_DEFS)
    inv = InventoryManager(drive_root)
    # Adopted, not downloaded: only a rule in the newer definitions knew it.
    inv.add_or_update("newdistro", "standard", "New Distro", "1.0",
                      make_iso("newdistro-1.0-amd64.iso"))
    make_iso("custom.iso")

    definitions_at(OLDER_DEFS)
    older = InventoryManager(drive_root)

    assert "newdistro::standard" in older.items
    assert older.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert sorted(os.listdir(managed_dir)) == ["custom.iso", "newdistro-1.0-amd64.iso",
                                               "veim_inventory.json"]
    older.save()
    assert _recorded_definitions(managed_dir) == NEWER_DEFS, "never lowered"


def test_definitions_that_catch_up_sort_the_drive_again(
        drive_root, managed_dir, make_iso, definitions_at):
    definitions_at(OLDER_DEFS)
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                      make_iso("archlinux-2026.09.01-x86_64.iso"), url="https://example.invalid/a.iso")
    make_iso("custom.iso")

    definitions_at(NEWER_DEFS)
    done = InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=_LATER)

    assert [(d.name, d.outcome) for d in done] == [("custom.iso", "moved")]


def test_older_definitions_keep_a_record_they_file_under_another_key(
        drive_root, managed_dir, make_iso, definitions_at):
    """Newer definitions moved an edition to a new key; older ones still read
    the file as the old key. The record stays as the newer ones filed it."""
    definitions_at(NEWER_DEFS)
    inv = InventoryManager(drive_root)
    fname = make_iso("debian-13.4.0-amd64-netinst.iso")
    inv.add_or_update("debian_netinst", "standard", "Debian Netinst", "13.4.0", fname)

    definitions_at(OLDER_DEFS)
    older = InventoryManager(drive_root)

    assert older.items["debian_netinst::standard"].filename == fname


# ---------------------------------------------- what an update takes and leaves

ARCH_1, ARCH_2, ARCH_3 = ("archlinux-2026.03.01-x86_64.iso", "archlinux-2026.09.01-x86_64.iso",
                          "archlinux-2026.12.01-x86_64.iso")


def _record(inv, name, version="", **kwargs):
    return inv.add_or_update("arch", "standard", "Arch Linux", version or name[10:20], name, 16,
                             url="https://example.invalid/" + name, **kwargs)


def _files(folder):
    return sorted(n for n in os.listdir(folder) if not n.startswith("veim_"))


def _raw_text(managed_dir):
    with open(os.path.join(managed_dir, "veim_inventory.json"), encoding="utf-8") as fh:
        return fh.read()


def _raw(managed_dir):
    with open(os.path.join(managed_dir, "veim_inventory.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _read_ventoy_json(drive_root):
    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture
def in_use(monkeypatch):
    """Files that cannot be deleted, as Windows treats a mounted ISO."""
    names, real = set(), os.remove

    def remove(path, *args, **kwargs):
        if os.path.basename(path) in names:
            raise PermissionError(13, "in use by another program")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(inventory.os, "remove", remove)
    return names


def test_an_update_takes_over_the_settings_of_the_old_iso(drive_root, managed_dir, make_iso):
    """Regression: persistence, a boot password or a place in image_list
    stayed with the old filename and silently stopped applying."""
    old, new = "/Managed_ISOs/" + ARCH_1, "/Managed_ISOs/" + ARCH_2
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _put(managed_dir, ARCH_1 + ".vcfg", 5)
    _put(managed_dir, ARCH_1 + ".sha256", 6)
    _ventoy_json(drive_root, persistence=[{"image": old, "backend": "/p.dat"}],
                 password={"menupwd": [{"file": old, "pwd": "x"}]}, image_list=["/x.iso", old])

    assert _record(inv, make_iso(ARCH_2)) == ""

    data = _read_ventoy_json(drive_root)
    assert data["persistence"] == [{"image": new, "backend": "/p.dat"}]
    assert data["password"] == {"menupwd": [{"file": new, "pwd": "x"}]}
    assert data["image_list"] == ["/x.iso", new]
    assert data["menu_alias"] == [{"image": new, "alias": "Arch Linux 2026.09.01"}]
    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"], "the checksum was of the old bytes"


def test_a_vcfg_the_new_iso_has_is_not_written_over(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _put(managed_dir, ARCH_1 + ".vcfg", 5)
    _put(managed_dir, ARCH_2 + ".vcfg", 7)
    _record(inv, make_iso(ARCH_2))
    assert os.path.getsize(os.path.join(managed_dir, ARCH_2 + ".vcfg")) == 7
    assert os.path.getsize(os.path.join(managed_dir, ARCH_1 + ".vcfg")) == 5


@pytest.mark.parametrize("known", [{}, {"replaces": ""}, {"replaces": "netboot.xyz.iso"}])
def test_an_update_under_the_same_name_drops_the_old_checksum(drive_root, managed_dir, make_iso,
                                                              known):
    inv = InventoryManager(drive_root)
    name = make_iso("netboot.xyz.iso")

    def land(version, **known):
        inv.add_or_update("netboot", "standard", "netboot", version, name, 16,
                          url="https://x/n.iso", **known)
    land("Latest", digest="aa")
    _put(managed_dir, name + ".sha256")

    land("Latest", digest="aa")
    assert name + ".sha256" in _files(managed_dir), "the very same bytes again"
    land("Latest", digest="bb", **known)
    assert _files(managed_dir) == [name]

    # The archive it came in is the same, so the image is.
    land("Latest", sha256="cc")
    _put(managed_dir, name + ".sha256")
    land("Latest", sha256="cc", digest="bb", **known)
    assert name + ".sha256" in _files(managed_dir)
    # Nothing known to tell by: most likely another build.
    land("Latest", **known)
    assert _files(managed_dir) == [name]


def test_only_the_iso_a_download_replaces_is_deleted(drive_root, managed_dir, make_iso):
    """Regression: an older ISO adopted while its edition was downloading was
    taken for the one being replaced, and deleted."""
    inv = InventoryManager(drive_root)
    make_iso(ARCH_1)
    adopt_all(inv)              # while ARCH_2 downloads, started with nothing to replace

    assert _record(inv, make_iso(ARCH_2), replaces="") == ""

    assert _files(managed_dir) == [ARCH_1, ARCH_2]
    assert sorted(i.filename for i in inv.get_all_items()) == [ARCH_1, ARCH_2]
    assert inv.items["arch::standard"].filename == ARCH_1

    # The newer one's own update, whatever key it is under.
    ck = next(ck for ck, i in inv.items.items() if i.filename == ARCH_2)
    assert _record(inv, make_iso(ARCH_3), ck=ck, replaces=ARCH_2) == ""
    assert _files(managed_dir) == [ARCH_1, ARCH_3]
    assert inv.items[ck].filename == ARCH_3


def test_the_old_iso_stays_when_the_new_one_is_not_there(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    assert "was kept" in _record(inv, ARCH_2)
    assert _files(managed_dir) == [ARCH_1]
    assert inv.items["arch::standard"].filename == ARCH_1


def test_an_iso_let_go_meanwhile_is_not_deleted(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    data = _raw(managed_dir)
    del data["arch::standard"]              # another window stopped managing it
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh)

    assert "was kept" in _record(inv, make_iso(ARCH_2), replaces=ARCH_1)

    assert _files(managed_dir) == [ARCH_1, ARCH_2]
    assert [i.filename for i in inv.get_all_items()] == [ARCH_2]


def test_a_new_release_differing_only_in_case_is_not_deleted_as_the_old_one(
        drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1.upper()), version="2026.03.01")
    if not os.path.exists(os.path.join(managed_dir, ARCH_1)):
        pytest.skip("case-sensitive filesystem: two files")
    assert _record(inv, ARCH_1) == ""
    assert os.path.exists(os.path.join(managed_dir, ARCH_1))
    assert len(inv.items) == 1


def test_an_old_iso_in_use_is_deleted_later_and_not_adopted_again(
        drive_root, managed_dir, make_iso, in_use):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    in_use.add(ARCH_1)

    problem = _record(inv, make_iso(ARCH_2))

    assert ARCH_1 in problem and "in use" in problem and problem == inv.last_error
    [entry] = _raw(managed_dir)["_to_delete"]       # a list: VEIM 1.3.0 skips it
    assert (entry[0], entry[1], entry[3]) == (ARCH_1, 1024, ARCH_2)
    assert inv.tidy_managed(lambda image: "Arch Linux", now=_LATER) == []
    assert _files(managed_dir) == [ARCH_1, ARCH_2]
    [old] = inv.unmanaged_images()
    assert old.to_delete and inv.find_candidates() == []

    in_use.clear()
    later = InventoryManager(drive_root)
    [done] = later.tidy_managed(lambda image: "Arch Linux", now=_LATER)
    assert (done.name, done.outcome, done.detail) == (ARCH_1, "deleted", ARCH_2)
    assert _files(managed_dir) == [ARCH_2]
    assert "_to_delete" not in _raw(managed_dir)


@pytest.mark.parametrize("wanted_again", [
    "downloaded", "adopted", "another file", "a copy put back", "being written", "left alone",
    "left alone in another window", "new one removed", "new one let go", "new one gone"])
def test_a_file_wanted_again_is_not_deleted_later(drive_root, managed_dir, make_iso, in_use,
                                                  wanted_again):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    in_use.add(ARCH_1)
    _record(inv, make_iso(ARCH_2))
    in_use.clear()

    busy = set()
    if wanted_again == "downloaded":
        _record(inv, ARCH_1, replaces="")
    elif wanted_again == "adopted":
        assert inv.adopt(_only(inv, "/Managed_ISOs/" + ARCH_1), "Arch Linux") == ""
    elif wanted_again == "another file":
        make_iso(ARCH_1, 999)
    elif wanted_again == "a copy put back":
        os.utime(os.path.join(managed_dir, ARCH_1), (_LATER - 9999, _LATER - 9999))
    elif wanted_again == "left alone":
        assert inv.set_excluded(ARCH_1, True) == ""
        inv.set_excluded(ARCH_1, False)
    elif wanted_again == "left alone in another window":
        data = _raw(managed_dir)
        data["_excluded"] = [ARCH_1]
        with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    elif wanted_again == "new one removed":
        assert inv.remove_entry("arch::standard") == ""
        assert not _only(inv, "/Managed_ISOs/" + ARCH_1).to_delete
    elif wanted_again == "new one let go":
        assert inv.release("arch::standard", exclude=False)
    elif wanted_again == "new one gone":
        os.remove(os.path.join(managed_dir, ARCH_2))
    else:
        busy = {ARCH_1}
    inv.tidy_managed(lambda image: "Arch Linux", busy=busy, now=_LATER)

    assert ARCH_1 in _files(managed_dir) or os.path.exists(os.path.join(drive_root, ARCH_1))


def test_an_old_iso_still_goes_when_its_replacement_is_replaced(drive_root, managed_dir, make_iso,
                                                                in_use):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    in_use.add(ARCH_1)
    _record(inv, make_iso(ARCH_2))
    in_use.clear()

    assert inv.make_room("arch::standard") == ""
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert _files(managed_dir) == [ARCH_1], "the only one there while the next downloads"

    _record(inv, make_iso(ARCH_3), ck="arch::standard", replaces=ARCH_2)
    inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert _files(managed_dir) == [ARCH_3]


def test_only_a_plain_name_is_ever_deleted_later(drive_root, managed_dir):
    _put(drive_root, "mine.iso", 3)
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump({"_to_delete": [["../mine.iso", 3, 0, "x.iso"], ["x"], "y", 5],
                   "_moved": [["/../x.iso", "/y.iso"], ["/x.iso", "y.iso"], ["/a//b", "/c"], 7],
                   "_made_room": [["../x.iso", "arch", "standard"], ["x.iso", 1, 2]]}, fh)
    inv = InventoryManager(drive_root)
    assert not inv.unreadable
    assert (inv.to_delete, inv.moved, inv.made_room) == ({}, {}, {})
    inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert os.path.exists(os.path.join(drive_root, "mine.iso"))


# --------------------------------------------------- deleted to make room

def test_a_record_waits_for_its_replacement(drive_root, managed_dir, make_iso):
    """Regression: coming back to the window during an update that had deleted
    its old ISO first dropped the record; its key went to the other ISO of the
    distro, and that one was deleted when the download landed."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _record(inv, make_iso(ARCH_2), replaces="")
    assert inv.items["arch::standard"].filename == ARCH_1
    inv.set_held("arch::standard", True)
    _ventoy_json(drive_root, persistence=[{"image": "/Managed_ISOs/" + ARCH_1, "backend": "/p"}])

    assert inv.make_room("arch::standard") == ""
    assert inv.awaiting == {ARCH_1} and _files(managed_dir) == [ARCH_2]
    # Another window tidies too, and forgets the record of the missing file.
    InventoryManager(drive_root).save()
    inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert inv.items["arch::standard"].filename == ARCH_1
    assert inv.size_problem(inv.items["arch::standard"]) == ""

    assert _record(inv, make_iso(ARCH_3), ck="arch::standard", replaces=ARCH_1) == ""

    assert _files(managed_dir) == [ARCH_2, ARCH_3]
    assert inv.items["arch::standard"].filename == ARCH_3 and len(inv.items) == 2
    assert inv.awaiting == set()
    assert _read_ventoy_json(drive_root)["persistence"][0]["image"] == "/Managed_ISOs/" + ARCH_3


def test_a_replacement_that_never_came_takes_the_record_with_it(drive_root, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.make_room("arch::standard")
    assert inv.remove_entry("arch::standard", delete_file=False) == ""
    assert inv.items == {} and inv.awaiting == set()
    assert InventoryManager(drive_root).items == {}


def _with_settings(drive_root, managed_dir, name):
    _put(managed_dir, name + ".vcfg", 5)
    _ventoy_json(drive_root, password={"menupwd": [{"file": "/Managed_ISOs/" + name, "pwd": "x"}]})


def _password_for(drive_root):
    return _read_ventoy_json(drive_root)["password"]["menupwd"][0]["file"].rsplit("/", 1)[1]


@pytest.mark.parametrize("how", ["resumed after a restart", "failed, then from the catalog"])
def test_an_interrupted_update_still_hands_over_the_settings(drive_root, managed_dir, make_iso, how):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    assert inv.make_room("arch::standard") == ""
    if how.startswith("failed"):
        inv.remove_entry("arch::standard", delete_file=False)
    else:
        inv = InventoryManager(drive_root)
    assert inv.items == {}
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []

    assert _record(inv, make_iso(ARCH_2), replaces="") == ""

    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"]
    assert _password_for(drive_root) == ARCH_2
    assert "_made_room" not in _raw(managed_dir)


def test_another_window_leaves_the_vcfg_of_an_update_under_way(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    other = InventoryManager(drive_root)
    assert other.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert _files(managed_dir) == [ARCH_1 + ".vcfg"]


def test_a_download_beside_an_update_under_way_takes_nothing_from_it(drive_root, managed_dir,
                                                                     make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    _record(inv, make_iso(ARCH_2), replaces="")
    assert _password_for(drive_root) == ARCH_1
    _record(inv, make_iso(ARCH_3), ck="arch::standard", replaces=ARCH_1)
    assert _password_for(drive_root) == ARCH_3
    assert _files(managed_dir) == [ARCH_2, ARCH_3, ARCH_3 + ".vcfg"]


def test_the_new_release_copied_in_by_hand_gets_the_settings(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")

    inv = InventoryManager(drive_root)
    make_iso(ARCH_2)
    [done] = inv.tidy_managed(lambda image: "Arch Linux", now=_LATER)

    assert done.outcome == "adopted" and _password_for(drive_root) == ARCH_2
    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"]
    assert "_made_room" not in _raw(managed_dir)


def test_settings_left_over_go_to_the_next_update_as_well(drive_root, managed_dir, make_iso):
    """One that names the ISO it replaces, which is another."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _record(inv, make_iso(ARCH_2), replaces="")
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_3), replaces=ARCH_2)
    assert _password_for(drive_root) == ARCH_3 and inv.made_room == {}


@contextlib.contextmanager
def _pulled_out_at(monkeypatch, name, call):
    """The stick goes as soon as `name` is no longer where it was."""
    class PulledOut(Exception):
        pass
    real = getattr(os, call)

    def last(path, *a):
        real(path, *a)
        if path.endswith(name):
            raise PulledOut()
    with monkeypatch.context() as patch:
        patch.setattr(inventory.os, call, last)
        with pytest.raises(PulledOut):
            yield


def test_making_room_is_written_down_before_the_iso_goes(drive_root, managed_dir, make_iso,
                                                         monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    with _pulled_out_at(monkeypatch, ARCH_1, "remove"):
        inv.make_room("arch::standard")
    _record(InventoryManager(drive_root), make_iso(ARCH_2), replaces="")
    assert _password_for(drive_root) == ARCH_2


def test_a_move_is_written_down_before_it_is_made(drive_root, managed_dir, make_iso, monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    with _pulled_out_at(monkeypatch, ARCH_1, "rename"):
        inv.release("arch::standard", exclude=True)
    InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=_LATER)
    data = _read_ventoy_json(drive_root)
    assert data["password"]["menupwd"][0]["file"] == "/" + ARCH_1
    assert "_moved" not in _raw(managed_dir)


def test_a_move_nothing_goes_by_costs_no_write(drive_root, managed_dir, monkeypatch):
    _put(managed_dir, "custom.iso")
    inv = InventoryManager(drive_root)
    monkeypatch.setattr(inventory, "write_whole", lambda *a: pytest.fail("a write"))
    [done] = inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert done.outcome == "moved"


def test_an_iso_put_back_keeps_its_own_settings(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    make_iso(ARCH_1)

    _record(InventoryManager(drive_root), make_iso(ARCH_2), replaces="")

    assert _files(managed_dir) == [ARCH_1, ARCH_1 + ".vcfg", ARCH_2]
    assert _password_for(drive_root) == ARCH_1


def test_an_interrupted_update_under_the_same_name_drops_the_old_checksum(
        drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso("netboot.xyz.iso"), version="1")
    _put(managed_dir, "netboot.xyz.iso.sha256")
    inv.make_room("arch::standard")
    inv = InventoryManager(drive_root)
    _record(inv, make_iso("netboot.xyz.iso"), version="2")
    assert _files(managed_dir) == ["netboot.xyz.iso"]


def test_an_iso_the_user_removed_leaves_nothing_to_the_next(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    inv.remove_entry("arch::standard", delete_file=True)
    _record(inv, make_iso(ARCH_2), replaces="")
    assert _password_for(drive_root) == ARCH_1


# ---------------------------------------- settings that cannot follow at once

@pytest.mark.parametrize("trouble", ["damaged", "write refused"])
def test_settings_are_handed_over_once_ventoy_json_allows_it(drive_root, managed_dir, make_iso,
                                                             monkeypatch, trouble):
    """Regression: the old ISO was deleted, and its password or persistence
    named the missing file for good."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    path = os.path.join(drive_root, "ventoy", "ventoy.json")
    with open(path, encoding="utf-8") as fh:
        good = fh.read()
    real = os.replace
    if trouble == "damaged":
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{ broken")
    else:
        def refuse(src, dst):
            if dst.endswith("ventoy.json"):
                raise PermissionError(13, "Access is denied")
            real(src, dst)
        monkeypatch.setattr("src.core.ventoy_config.os.replace", refuse)

    problem = _record(inv, make_iso(ARCH_2))
    assert "ventoy.json" in problem and "try again later" in problem
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []

    if trouble == "damaged":
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(good)
    monkeypatch.setattr("src.core.ventoy_config.os.replace", real)
    later = InventoryManager(drive_root)
    assert later.tidy_managed(_names_for_catalog, now=_LATER) == []

    assert _password_for(drive_root) == ARCH_2
    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"]
    assert "_moved" not in _raw(managed_dir)


@pytest.mark.parametrize("held", ["ventoy.json", "veim_inventory.json"])
@pytest.mark.parametrize("restart", [False, True])
def test_a_menu_name_that_could_not_be_written_is_caught_up(drive_root, managed_dir, make_iso,
                                                            monkeypatch, held, restart):
    if restart and held == "veim_inventory.json":
        pytest.skip("the drive does not know the ISO then, and adopts it")
    inv, real = InventoryManager(drive_root), os.replace

    def refuse(src, dst):
        if dst.endswith(held):
            raise PermissionError(13, "Access is denied")
        real(src, dst)
    monkeypatch.setattr("src.core.ventoy_config.os.replace", refuse)
    assert "Access is denied" in _record(inv, make_iso(ARCH_1))
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    monkeypatch.setattr("src.core.ventoy_config.os.replace", real)

    if restart:
        inv = InventoryManager(drive_root)
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    [entry] = _read_ventoy_json(drive_root)["menu_alias"]
    assert entry["image"] == "/Managed_ISOs/" + ARCH_1


def test_a_ventoy_json_that_cannot_be_read_is_told_once(drive_root, make_iso, monkeypatch):
    """Regression: once more with every update, until it covered the page."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    os.makedirs(os.path.join(drive_root, "ventoy"), exist_ok=True)
    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), "w", encoding="utf-8") as fh:
        fh.write("{ broken")
    _record(inv, make_iso(ARCH_2))
    reads, real = [], VentoyConfig.load
    monkeypatch.setattr(VentoyConfig, "load", lambda self: reads.append(1) or real(self))
    problem = _record(inv, make_iso(ARCH_3))
    assert len(inv.moved) == 2 and problem.count("could not be read") == 1
    for n in range(4, 10):
        _record(inv, make_iso(ARCH_3.replace("2026", f"203{n}")))
    before = len(reads)
    assert inv.set_held("arch::standard", True) == ""
    assert inv.last_error.count("could not be read") == 1
    assert len(reads) - before <= 3, "read again for every update there was"


def test_a_vcfg_in_use_is_told_and_follows_later(drive_root, managed_dir, make_iso, monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _put(managed_dir, ARCH_1 + ".vcfg", 5)
    _ventoy_json(drive_root, custom_boot=[{"file": "/Managed_ISOs/" + ARCH_1,
                                           "vcfg": f"/Managed_ISOs/{ARCH_1}.vcfg"}])
    real = os.rename

    def rename(src, dst):
        if src.endswith(".vcfg"):
            raise PermissionError(13, "in use by another program")
        real(src, dst)
    monkeypatch.setattr(inventory.os, "rename", rename)

    problem = _record(inv, make_iso(ARCH_2))

    assert ARCH_1 + ".vcfg" in problem and "in use" in problem
    assert _read_ventoy_json(drive_root)["custom_boot"] == [
        {"file": "/Managed_ISOs/" + ARCH_2, "vcfg": f"/Managed_ISOs/{ARCH_1}.vcfg"}]
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert _files(managed_dir) == [ARCH_1 + ".vcfg", ARCH_2]
    # On to the next release before it could follow.
    _record(inv, make_iso(ARCH_3))

    monkeypatch.setattr(inventory.os, "rename", real)
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert _files(managed_dir) == [ARCH_3, ARCH_3 + ".vcfg"]
    assert _read_ventoy_json(drive_root)["custom_boot"] == [
        {"file": "/Managed_ISOs/" + ARCH_3, "vcfg": f"/Managed_ISOs/{ARCH_3}.vcfg"}]
    assert inv.moved == {}


def test_settings_follow_an_iso_let_go_of_later_too(drive_root, managed_dir, make_iso, monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    path = os.path.join(drive_root, "ventoy", "ventoy.json")
    os.rename(path, path + ".good")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{ broken")

    assert inv.release("arch::standard", exclude=True) == "/" + ARCH_1

    os.replace(path + ".good", path)
    inv.tidy_managed(_names_for_catalog, now=_LATER)
    data = _read_ventoy_json(drive_root)
    assert data["password"]["menupwd"][0]["file"] == "/" + ARCH_1


def test_making_room_says_why_it_could_not(drive_root, managed_dir, make_iso, in_use):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    in_use.add(ARCH_1)
    assert "in use" in inv.make_room("arch::standard")
    assert inv.awaiting == set() and ARCH_1 in _files(managed_dir)


# ------------------------------------------------------- two at one drive

def test_two_windows_do_not_lose_each_others_changes(drive_root, managed_dir, make_iso):
    """Regression: each wrote the whole inventory as it had last read it."""
    make_iso("debian-13.4.0-amd64-netinst.iso")
    a, b = InventoryManager(drive_root), InventoryManager(drive_root)

    _record(a, make_iso(ARCH_1))
    b.set_excluded("memtest86plus-8.10-x86_64.iso", True)
    [candidate] = b.find_candidates()
    assert b.adopt(candidate, "Debian Netinst") == ""
    a.set_held("arch::standard", True)
    b.add_or_update("grml", "full", "Grml Full", "2026.09", make_iso("grml-full-2026.09-amd64.iso"))
    a.set_display_names({"arch::standard": "Arch"})
    assert a.remove_item("debian", "netinst") == ""

    now = InventoryManager(drive_root)
    assert {ck: (i.display_name, i.held) for ck, i in now.items.items()} == {
        "arch::standard": ("Arch", True), "grml::full": ("Grml Full", False)}
    assert now.excluded == {"memtest86plus-8.10-x86_64.iso"}


def test_a_key_still_means_the_same_iso_after_another_window_wrote(
        drive_root, managed_dir, make_iso):
    """The first ISO of a distro goes; on reading again the second would move
    up to its key, under which a row or a transfer still means the first."""
    for name in (ARCH_1, ARCH_2):
        make_iso(name)
    a = InventoryManager(drive_root)
    adopt_all(a)
    b = InventoryManager(drive_root)
    first, second = (next(ck for ck, i in a.items.items() if i.filename == n)
                     for n in (ARCH_1, ARCH_2))

    assert b.remove_item("arch", "standard") == ""
    assert _files(managed_dir) == [ARCH_2]

    assert a.remove_entry(first) == "", "gone already"
    assert _files(managed_dir) == [ARCH_2], "the other ISO was deleted"
    assert list(a.items) == [second]


def test_a_key_made_from_an_old_name_is_not_given_out_twice(drive_root, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _record(inv, make_iso(ARCH_2), replaces="")
    ck = "arch::standard::" + ARCH_2[:-4]
    _record(inv, make_iso(ARCH_3), ck=ck, replaces=ARCH_2)
    _record(inv, make_iso(ARCH_2), replaces="")
    assert sorted(i.filename for i in inv.items.values()) == [ARCH_1, ARCH_2, ARCH_3]


# ---------------------------------------------------------- the drive is gone

def test_an_unplugged_drive_keeps_its_list_and_is_not_written_to(tmp_path):
    """Regression: a glance at VEIM while the stick was out emptied the list,
    and the next download wrote that over the real inventory."""
    root = tmp_path / "usb"
    managed = root / "Managed_ISOs"
    managed.mkdir(parents=True)
    (managed / ARCH_1).write_bytes(b"iso")
    (managed / ARCH_2).write_bytes(b"iso")
    inv = InventoryManager(str(root))
    _record(inv, ARCH_1)
    assert inv.present()

    os.rename(root, tmp_path / "away")
    assert not inv.present()
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert list(inv.items) == ["arch::standard"]
    for failed in (_record(inv, ARCH_2), inv.set_held("arch::standard", True), inv.save(),
                   inv.remove_entry("arch::standard"), inv.make_room("arch::standard"),
                   inv.set_excluded("x.iso", True), inv.set_aside(),
                   inv.show_in_menu("/x.iso"),
                   inv.set_image_alias(UnmanagedImage("x.iso", 0, None, False, ""), "X")):
        assert "not connected" in failed and inv.last_error
    assert inv.release("arch::standard", exclude=True) == "" and "arch::standard" in inv.items
    assert not root.exists(), "a folder was made where the drive had been"

    os.rename(tmp_path / "away", root)
    assert inv.present()
    assert _record(inv, ARCH_2, replaces="") == ""
    assert len(InventoryManager(str(root)).items) == 2


def _volume(device=1, size=100, uuid="", is_mount=True):
    return inventory._Volume(device, size, uuid, is_mount)


@pytest.mark.parametrize("opened, now, there", [
    (_volume(), None, False),
    (_volume(), _volume(), True),
    (_volume(), _volume(is_mount=False), False),            # only its mount point is left
    (_volume(is_mount=False), _volume(is_mount=False), True),       # a folder was opened
    (_volume(uuid="A"), _volume(uuid="B"), False),          # another stick, same device number
    (_volume(uuid="A"), _volume(device=2, uuid="A"), True),         # plugged in again
    (_volume(), _volume(device=2, size=200), False),
])
def test_another_volume_at_the_same_path_is_not_the_drive(
        drive_root, monkeypatch, opened, now, there):
    monkeypatch.setattr(inventory, "_volume_at", lambda path: opened)
    inv = InventoryManager(drive_root)
    monkeypatch.setattr(inventory, "_volume_at", lambda path: now)
    assert inv.present() == there


def test_another_stick_under_the_same_letter_is_left_alone(drive_root, managed_dir, make_iso,
                                                           monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    make_iso("custom.iso")
    monkeypatch.setattr(inventory, "_volume_at", lambda path: _volume(device=99, size=7))

    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert inv.remove_entry("arch::standard")
    assert _files(managed_dir) == [ARCH_1, "custom.iso"]


# --------------------------------------------------- a damaged inventory

def _damage(managed_dir):
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        fh.write('{"arch::standard": {"key": "ar')


def test_a_damaged_inventory_refuses_every_change_and_says_so(drive_root, managed_dir, make_iso):
    """Regression: adoptions and downloads looked as if they had worked, and
    were gone the next time the window came to the front."""
    make_iso(ARCH_1)
    _damage(managed_dir)
    inv = InventoryManager(drive_root)
    image = _only(inv, "/Managed_ISOs/" + ARCH_1)

    for failed in (inv.adopt(image, "Arch Linux"), inv.delete_image(image), inv.save(),
                   inv.set_excluded(ARCH_1, True)):
        assert "could not be read" in failed and inv.last_error
    assert inv.items == {} and _files(managed_dir) == [ARCH_1]


def test_a_download_that_lands_while_the_inventory_is_damaged_is_recorded_later(
        drive_root, managed_dir, make_iso):
    """Regression: the new ISO was adopted under a second key, and what was set
    for the one deleted to make room stayed with that for good."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    good = _raw(managed_dir)
    _damage(managed_dir)

    assert "could not be read" in _record(inv, make_iso(ARCH_2), ck="arch::standard",
                                          replaces=ARCH_1)
    assert inv.unrecorded and inv.items["arch::standard"].filename == ARCH_2
    assert _raw_text(managed_dir).startswith('{"arch::')

    with open(inv.inventory_file, "w", encoding="utf-8") as fh:
        json.dump(good, fh)
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert not inv.unrecorded
    assert [i.filename for i in InventoryManager(drive_root).items.values()] == [ARCH_2]
    assert _password_for(drive_root) == ARCH_2
    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"]


def test_the_old_iso_goes_once_the_inventory_can_be_read_again(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    good = _raw(managed_dir)
    _damage(managed_dir)
    _record(inv, make_iso(ARCH_2))
    assert _files(managed_dir) == [ARCH_1, ARCH_2]
    with open(inv.inventory_file, "w", encoding="utf-8") as fh:
        json.dump(good, fh)
    [done] = inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert (done.name, done.outcome) == (ARCH_1, "deleted")
    assert _files(managed_dir) == [ARCH_2]


def test_a_failed_update_leaves_no_record_behind_a_damaged_inventory(drive_root, managed_dir,
                                                                     make_iso):
    """Regression: a row stayed for an ISO that is not there."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.make_room("arch::standard")
    good = _raw(managed_dir)
    _damage(managed_dir)
    assert "could not be read" in inv.remove_entry("arch::standard", delete_file=False)
    assert inv.items == {} and inv.awaiting == set()
    with open(inv.inventory_file, "w", encoding="utf-8") as fh:
        json.dump(good, fh)
    inv.load()
    assert inv.items == {} and list(inv.made_room) == [ARCH_1]


def test_setting_a_damaged_inventory_aside_starts_a_new_one(drive_root, managed_dir, make_iso):
    make_iso("debian-13.4.0-amd64-netinst.iso")
    _damage(managed_dir)
    _put(drive_root, "veim_inventory.damaged.json", 1)      # from the last time
    inv = InventoryManager(drive_root)

    assert inv.set_aside() == ""

    assert not inv.unreadable
    with open(os.path.join(drive_root, "veim_inventory.damaged (2).json"), encoding="utf-8") as fh:
        assert fh.read().startswith('{"arch::')
    [done] = inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert done.outcome == "adopted"
    assert list(InventoryManager(drive_root).items) == ["debian::netinst"]


def test_damage_while_veim_is_open_loses_nothing(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _damage(managed_dir)
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert inv.unreadable and list(inv.items) == ["arch::standard"]
    assert inv.set_aside() == ""
    assert InventoryManager(drive_root).items["arch::standard"].url


def test_an_inventory_that_can_be_read_after_all_is_not_set_aside(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.unreadable = True                   # something held the file for a moment
    assert inv.set_aside() == ""
    assert not inv.unreadable and list(inv.items) == ["arch::standard"]
    assert not [n for n in os.listdir(drive_root) if "damaged" in n]


@pytest.fixture
def read_only(monkeypatch):
    """Turn on to have every write of a JSON file fail."""
    real, on = os.replace, []

    def swap(src, dst):
        if on:
            raise OSError(28, "No space left on device")
        real(src, dst)
    monkeypatch.setattr("src.core.ventoy_config.os.replace", swap)
    return on


def test_a_failed_write_is_told_and_not_shown_as_done(drive_root, managed_dir, make_iso, read_only):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    make_iso("debian-13.4.0-amd64-netinst.iso")
    make_iso("custom.iso")
    read_only.append(True)

    assert "No space left" in inv.set_held("arch::standard", True)
    assert "No space left" in inv.last_error
    assert not inv.items["arch::standard"].held
    [candidate] = inv.find_candidates()
    assert "No space left" in inv.adopt(candidate, "Debian Netinst")
    assert list(inv.items) == ["arch::standard"]
    # What is managed cannot be recorded, so nothing is moved out as unmanaged.
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert "No space left" in inv.last_error
    assert _files(managed_dir) == [ARCH_1, "custom.iso", "debian-13.4.0-amd64-netinst.iso"]

    read_only.clear()
    assert inv.set_held("arch::standard", True) == "" and inv.last_error == ""


def test_a_deleted_iso_is_not_told_as_one_that_could_not_be(drive_root, managed_dir, make_iso,
                                                            read_only):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    read_only.append(True)
    assert inv.remove_entry("arch::standard", delete_file=True) == ""
    assert "No space left" in inv.last_error
    assert _files(managed_dir) == [] and inv.items == {}
    assert InventoryManager(drive_root).items == {}


def test_an_iso_that_landed_is_not_forgotten_when_it_cannot_be_recorded(
        drive_root, managed_dir, make_iso, read_only):
    """Regression: the old ISO was deleted, the next look at the drive read the
    old inventory, and the new ISO was moved out as one VEIM did not know."""
    inv = InventoryManager(drive_root)

    def land(name, version, **kwargs):
        return inv.add_or_update("bazzite", "desktop", "Bazzite", version, make_iso(name), 1024,
                                 url="https://example.invalid/", digest=version, **kwargs)
    land("custom-a.iso", "1")
    read_only.append(True)

    problem = land("custom-b.iso", "2", replaces="custom-a.iso")

    assert "No space left" in problem and "custom-a.iso is kept" in problem
    assert inv.tidy_managed(_names_for_catalog, now=_LATER) == []
    assert "No space left" in inv.last_error
    assert _files(managed_dir) == ["custom-a.iso", "custom-b.iso"]
    assert [(ck, i.filename) for ck, i in inv.items.items()] == [("bazzite::desktop", "custom-b.iso")]
    # Deleting something else is what may make room for it.
    assert inv.delete_image(UnmanagedImage(
        make_iso("x.iso") and "Managed_ISOs/x.iso", 0, None, False, "")) == ""

    other = InventoryManager(drive_root)        # knows only what the drive says
    assert [i.filename for i in other.items.values()] == ["custom-a.iso"]
    read_only.clear()
    other.set_excluded("y.iso", True)
    [done] = inv.tidy_managed(_names_for_catalog, now=_LATER)

    assert (done.name, done.outcome) == ("custom-a.iso", "deleted")
    assert _files(managed_dir) == ["custom-b.iso"]
    now = InventoryManager(drive_root)
    assert now.items["bazzite::desktop"].digest == "2" and now.excluded == {"y.iso"}


def test_the_inventory_names_the_new_iso_before_the_old_one_is_deleted(
        drive_root, managed_dir, make_iso, monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    make_iso(ARCH_2)
    real, seen = os.remove, []

    def remove(path):
        if path.endswith(ARCH_1):
            seen.append(_raw(managed_dir)["arch::standard"]["filename"])
        real(path)
    monkeypatch.setattr(inventory.os, "remove", remove)
    _record(inv, ARCH_2)
    assert seen == [ARCH_2]


def test_a_file_that_cannot_be_looked_at_is_not_a_missing_one(drive_root, managed_dir, make_iso,
                                                              monkeypatch):
    """Regression: a read error on one ISO dropped its record, and the next
    change wrote that to the drive."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso("custom.iso"), version="1")
    _record(inv, make_iso(ARCH_2), replaces="")
    real, bad = os.stat, [True]

    def failing(path, *args, **kwargs):
        if bad and str(path).endswith("custom.iso"):
            raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)
    exists = os.path.exists
    monkeypatch.setattr(inventory.os, "stat", failing)
    monkeypatch.setattr(inventory.os.path, "exists", lambda path: exists(path) and not (
        bad and str(path).endswith("custom.iso")))

    second = next(ck for ck, i in inv.items.items() if i.filename == ARCH_2)
    assert inv.set_held(second, True) == ""
    bad.clear()

    assert {i.filename for i in InventoryManager(drive_root).items.values()} == {"custom.iso", ARCH_2}


def test_a_file_that_cannot_be_deleted_keeps_its_record(drive_root, managed_dir, make_iso, in_use):
    """Regression: "Delete File" on a mounted ISO did nothing and said nothing."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    in_use.add(ARCH_1)
    assert "in use" in inv.remove_entry("arch::standard")
    assert "arch::standard" in inv.items
    in_use.clear()
    assert inv.remove_entry("arch::standard") == "" and _files(managed_dir) == []


# ------------------------------------------- files that belong to an image

def test_a_checksum_beside_a_managed_iso_stays(drive_root, managed_dir, make_iso):
    """Ventoy compares an image with it at boot, and looks nowhere else."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    for suffix in (".md5", ".sha1", ".sha256", ".sha512"):
        _put(managed_dir, ARCH_1 + suffix)
    _put(managed_dir, "notes.sha256")

    done = inv.tidy_managed(_names_for_catalog, now=_LATER)

    assert [d.name for d in done] == ["notes.sha256"]
    assert len(_files(managed_dir)) == 5


def test_an_image_takes_its_companions_in_and_out(drive_root, managed_dir):
    name = "debian-13.4.0-amd64-netinst.iso"
    for n in (name, name + ".vcfg", name + ".sha256"):
        _put(drive_root, n)
    inv = InventoryManager(drive_root)
    adopt_all(inv)
    assert _files(managed_dir) == [name, name + ".sha256", name + ".vcfg"]
    inv.release("debian::netinst", exclude=True)
    assert _files(managed_dir) == []
    assert os.path.exists(os.path.join(drive_root, name + ".sha256"))


def test_a_checksum_waits_for_the_image_that_is_still_arriving(drive_root, managed_dir):
    """Small, it is there long before its ISO, and must not be sent off alone."""
    _put(managed_dir, "custom.iso.sha256")
    _put(managed_dir, "custom.iso")
    now = time.time() + 3600
    os.utime(os.path.join(managed_dir, "custom.iso"), (now, now))
    assert InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=now) == []


def test_the_record_of_a_partial_file_goes_when_that_is_gone(drive_root, managed_dir):
    """An older VEIM finishes a download and knows nothing of the record."""
    for name in ("done.iso.meta.part", "busy.iso.meta.part", "half.iso.part",
                 "half.iso.meta.part", "c.iso.copy.part", "c.iso.copy.meta.part"):
        _put(managed_dir, name)
    inv = InventoryManager(drive_root)
    inv.tidy_managed(_names_for_catalog, busy={"busy.iso"})
    assert "done.iso.meta.part" in _files(managed_dir), "it may be a download just beginning"
    inv.tidy_managed(_names_for_catalog, busy={"busy.iso"}, now=_LATER)
    assert _files(managed_dir) == ["busy.iso.meta.part", "c.iso.copy.meta.part", "c.iso.copy.part",
                                   "half.iso.meta.part", "half.iso.part"]


@pytest.mark.parametrize("inside, moved", [("fresh.iso", False), ("fresh.txt", False),
                                           ("old.iso.part", True)])
def test_a_folder_something_is_being_copied_into_is_left_alone(drive_root, managed_dir,
                                                               inside, moved):
    """One large file on its way does not touch the folder's own time. A
    partial file abandoned long ago does not hold the folder."""
    _put(managed_dir, "set/debian-13.4.0-amd64-netinst.iso")
    path = _put(managed_dir, "set/deep/" + inside)
    if not moved:
        os.utime(path, (_LATER, _LATER))

    done = InventoryManager(drive_root).tidy_managed(_names_for_catalog, now=_LATER)

    assert bool(done) == moved
    assert os.path.exists(path) != moved


# ------------------------------------------------------------- left alone

def test_letting_go_of_an_iso_says_nothing_about_its_twin(drive_root, managed_dir, make_iso):
    """Regression: with a file of that name in the root, the one let go of
    gets a new name, and the answer went to the one in the root instead."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _put(drive_root, ARCH_1)

    assert inv.release("arch::standard", exclude=True) == f"/{ARCH_1[:-4]} (2).iso"

    assert not _only(inv, "/" + ARCH_1).excluded
    assert InventoryManager(drive_root).excluded == set()


def test_letting_go_is_remembered_when_the_file_cannot_be_moved(drive_root, managed_dir, make_iso,
                                                                monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    monkeypatch.setattr(InventoryManager, "_evict", lambda self, name: ("", "in use"))
    assert inv.release("arch::standard", exclude=True) == ""
    assert InventoryManager(drive_root).excluded == {ARCH_1}


# -------------------------------------------------- what a record remembers

def test_holding_skipping_and_verifying_are_remembered(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1), digest="aa")
    assert inv.set_held("arch::standard", True) == ""
    assert inv.skip_version("arch::standard", "2026.09.01") == ""
    assert inv.set_verified("arch::standard", "aa") == ""

    item = InventoryManager(drive_root).items["arch::standard"]
    assert (item.held, item.skipped_version, item.digest) == (True, "2026.09.01", "aa")
    assert item.verified_at

    _record(inv, ARCH_1)                    # the same release, downloaded again
    assert inv.items["arch::standard"].held and not inv.items["arch::standard"].verified_at
    _record(inv, make_iso(ARCH_2))
    item = inv.items["arch::standard"]
    assert not item.held and item.skipped_version == "" and item.digest == ""


@pytest.mark.parametrize("digest, sha256, url, expected", [
    ("d", "s", "https://x/a.iso", "d"),
    ("", "s", "https://x/a.iso", "s"),
    ("", "s", "https://x/a.iso.zip", ""),           # the archive's, not the image's
    ("", "s", "https://x/a.zip/download", ""),
    ("d", "s", "https://x/a.zip", "d"),
])
def test_the_digest_a_file_is_checked_against(digest, sha256, url, expected):
    assert InventoryItem("k", "f", "n", "1", "a.iso", sha256=sha256, url=url,
                         digest=digest).expected_digest == expected


def test_a_size_that_differs_from_the_record_is_told(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    inv.add_or_update("arch", "standard", "Arch Linux", "1", make_iso(ARCH_1, 1024), 1024)
    item = inv.items["arch::standard"]
    assert inv.size_problem(item) == ""
    make_iso(ARCH_1, 1000)
    assert "1000 bytes" in inv.size_problem(item) and "1024 bytes" in inv.size_problem(item)
    os.remove(os.path.join(managed_dir, ARCH_1))
    assert "any more" in inv.size_problem(item)


# ----------------------------------------------------------------- listing

@pytest.mark.skipif(os.name != "nt", reason="drive letters")
def test_a_search_root_on_another_drive_is_none_of_this_one(drive_root):
    _put(drive_root, "custom.iso")
    letter = "Q" if drive_root[0].upper() != "Q" else "R"
    _ventoy_json(drive_root, control=[{"VTOY_DEFAULT_SEARCH_ROOT": f"/{letter}:/x"}])
    assert [i.path for i in InventoryManager(drive_root).unmanaged_images()] == ["custom.iso"]


def test_the_listing_can_run_apart_from_the_manager(drive_root, managed_dir, make_iso):
    import threading
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _put(drive_root, "tools/shellx64.efi", 20)
    _ventoy_json(drive_root, menu_alias=[{"image": "/tools/shellx64.efi", "alias": "Shell"}])
    expected = inv.unmanaged_images()

    scan, result = inv.image_scan(), []
    inv.items.clear()                   # what happens to the manager is no concern of it
    inv.ventoy_config = None
    thread = threading.Thread(target=lambda: result.append(scan()))
    thread.start()
    thread.join()

    assert result == [expected]
    assert [(i.path, i.size_bytes, i.alias) for i in expected] == [("tools/shellx64.efi", 20, "Shell")]


def test_tidying_asks_nothing_about_a_managed_iso_it_leaves_alone(drive_root, managed_dir, make_iso,
                                                                  monkeypatch):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    asked, real = [], os.path.lexists
    monkeypatch.setattr(inventory.os.path, "lexists",
                        lambda path: asked.append(path) or real(path))
    inv.tidy_managed(_names_for_catalog, now=_LATER)
    assert [p for p in asked if ARCH_1 in p] == []


def test_the_boot_menu_settings_of_the_user_are_told_and_one_can_be_added_to(
        drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    path = "/Managed_ISOs/" + make_iso(ARCH_1)
    _record(inv, ARCH_1)
    assert inv.menu_problem(path) == ""
    _ventoy_json(drive_root, image_list=["/x.iso"], persistence=[{"image": path, "backend": "/p"}])

    assert inv.settings_for(path) == ["persistence"]
    assert "image_list" in inv.menu_problem(path)
    assert inv.show_in_menu(path) == "" and inv.menu_problem(path) == ""
    assert _read_ventoy_json(drive_root)["image_list"] == ["/x.iso", path]


def test_nothing_is_moved_to_where_uefi_does_not_look(drive_root, managed_dir):
    """control_uefi alone decides there: the image would leave the menu."""
    name = "debian-13.4.0-amd64-netinst.iso"
    _put(drive_root, "ISO/" + name)
    _ventoy_json(drive_root, control_uefi=[{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}])
    inv = InventoryManager(drive_root)
    [candidate] = inv.find_candidates()
    assert "boot menu" in inv.adopt(candidate, "Debian Netinst")
    assert os.path.exists(os.path.join(drive_root, "ISO", name))


# ------------------------------------------------ written by an older VEIM

def _saved_by_an_older_version(managed_dir, **changes):
    """VEIM 1.3 writes the fields it knows, and drops every other entry."""
    known = ("key", "flavor_id", "display_name", "version", "filename", "size_bytes", "sha256",
             "url", "installed_at")
    data = {ck: {**{k: val[k] for k in known}, **changes} for ck, val in _raw(managed_dir).items()
            if isinstance(val, dict)}
    with open(os.path.join(managed_dir, "veim_inventory.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def test_what_was_said_about_an_iso_outlives_an_older_version(drive_root, managed_dir, make_iso):
    """Regression: a version the user keeps was deleted by the next Update All."""
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.set_held("arch::standard", True)
    inv.skip_version("arch::standard", "2026.12.01")
    inv.set_verified("arch::standard", "a" * 64)
    before = inv.items["arch::standard"].to_dict()

    _saved_by_an_older_version(managed_dir)
    inv = InventoryManager(drive_root)
    assert inv.items["arch::standard"].to_dict() == before
    inv.set_damaged("arch::standard")
    _saved_by_an_older_version(managed_dir)
    assert InventoryManager(drive_root).items["arch::standard"].damaged


def test_what_was_taken_back_does_not_return(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.set_held("arch::standard", True)
    notes = os.path.join(managed_dir, inventory.NOTES_FILENAME)
    assert os.path.exists(notes)
    inv.set_held("arch::standard", False)
    assert not os.path.exists(notes) and "_noted" not in _raw(managed_dir), \
        "a drive that needs none has no new file"
    assert not InventoryManager(drive_root).items["arch::standard"].held

    # Nor when an older version has downloaded something else since.
    inv.set_held("arch::standard", True)
    inv.set_damaged("arch::standard")
    _saved_by_an_older_version(managed_dir, installed_at="2026-12-20 10:00:00")
    item = InventoryManager(drive_root).items["arch::standard"]
    assert item.held and not item.damaged, "the same release, in another file"
    _saved_by_an_older_version(managed_dir, version="2026.04.01", filename="x.iso")
    make_iso("x.iso")
    assert not InventoryManager(drive_root).items["arch::standard"].held


def test_the_notes_never_tell_of_a_change_that_was_not_made(drive_root, managed_dir, make_iso,
                                                            monkeypatch):
    inv, real = InventoryManager(drive_root), os.replace
    _record(inv, make_iso(ARCH_1))
    locked = []

    def refuse(src, dst):
        if dst.endswith("veim_inventory.json") and locked:
            raise PermissionError(13, "Access is denied")
        real(src, dst)
    monkeypatch.setattr("src.core.ventoy_config.os.replace", refuse)
    for held in (True, False):
        locked[:] = [True]
        assert "Access is denied" in inv.set_held("arch::standard", held)
        locked.clear()
        assert InventoryManager(drive_root).items["arch::standard"].held is not held
        assert inv.set_held("arch::standard", held) == ""
        assert InventoryManager(drive_root).items["arch::standard"].held is held


def test_notes_that_cannot_be_deleted_do_not_count(drive_root, managed_dir, make_iso, in_use):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    inv.set_held("arch::standard", True)
    in_use.add(inventory.NOTES_FILENAME)
    assert inv.set_held("arch::standard", False) == ""
    assert not InventoryManager(drive_root).items["arch::standard"].held


def test_what_is_left_to_do_outlives_an_older_version(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _with_settings(drive_root, managed_dir, ARCH_1)
    inv.make_room("arch::standard")
    # It also takes the .vcfg for something that does not belong there.
    _saved_by_an_older_version(managed_dir)
    os.rename(os.path.join(managed_dir, ARCH_1 + ".vcfg"),
              os.path.join(drive_root, ARCH_1 + ".vcfg"))

    _record(InventoryManager(drive_root), make_iso(ARCH_2), replaces="")
    assert _password_for(drive_root) == ARCH_2
    assert _files(managed_dir) == [ARCH_2, ARCH_2 + ".vcfg"]


def test_notes_that_cannot_be_read_are_none(drive_root, managed_dir, make_iso):
    inv = InventoryManager(drive_root)
    _record(inv, make_iso(ARCH_1))
    _saved_by_an_older_version(managed_dir)
    for broken in ("{", "[]", '{"records": 5}', '{"records": [5, {"filename": null}]}'):
        with open(os.path.join(managed_dir, inventory.NOTES_FILENAME), "w") as fh:
            fh.write(broken)
        assert len(InventoryManager(drive_root).items) == 1

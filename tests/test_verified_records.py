"""What the inventory remembers of an image that was read back."""
import json

import pytest

from src.core.inventory import InventoryManager

ARCH = "arch::standard"


@pytest.fixture
def manager(drive_root, make_iso):
    make_iso("archlinux-2026.09.01-x86_64.iso", 1000)
    manager = InventoryManager(drive_root)
    manager.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                          "archlinux-2026.09.01-x86_64.iso", 1000, url="https://e.invalid/x.iso")
    return manager


def written(manager):
    with open(manager.inventory_file, encoding="utf-8") as f:
        return json.load(f)[ARCH]


def test_a_damaged_image_is_still_known_as_one_the_next_time(manager, drive_root):
    manager.set_verified(ARCH, "a" * 64)
    assert manager.set_damaged(ARCH) == ""

    again = InventoryManager(drive_root).items[ARCH]
    assert again.damaged and not again.verified_at
    assert again.digest == "a" * 64, "what it should be is still to be compared with"


def test_found_intact_it_is_not_damaged_any_more(manager):
    manager.set_damaged(ARCH)
    manager.set_verified(ARCH, "a" * 64)

    item = manager.items[ARCH]
    assert not item.damaged and item.verified_at
    assert "damaged" not in written(manager), "every drive would get a new field"


def test_a_checksum_the_project_published_is_kept_when_it_is_found_later(manager):
    manager.set_verified(ARCH, "a" * 64)
    assert manager.items[ARCH].sha256 == ""

    manager.set_verified(ARCH, "a" * 64, published="a" * 64)
    assert written(manager)["sha256"] == "a" * 64


def test_a_new_download_takes_the_damage_away(manager):
    manager.set_damaged(ARCH)
    manager.add_or_update("arch", "standard", "Arch Linux", "2026.09.01",
                          "archlinux-2026.09.01-x86_64.iso", 1000, digest="b" * 64)
    assert not manager.items[ARCH].damaged

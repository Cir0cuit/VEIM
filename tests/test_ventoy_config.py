"""ventoy.json bookkeeping.

The boot menu's names live in ventoy.json, shared with whatever the user put
there by hand. Every slip here either renames an image the user named
themselves or leaves a menu entry pointing at nothing.
"""
import json
import os

import pytest

from src.core.ventoy_config import VentoyConfig, is_bootable


@pytest.mark.parametrize("name", [
    "a.iso", "B.ISO", "win.wim", "disk.img", "x.vhd", "x.VHDX", "netboot.xyz.efi",
    "win11.vhd.vtoy",
])
def test_ventoy_boots_these(name):
    assert is_bootable(name)


@pytest.mark.parametrize("name", [
    "a.iso.part", "a.iso.zip", "readme.txt", "veim_inventory.json", ".ventoyignore", "iso",
])
def test_ventoy_does_not_boot_these(name):
    assert not is_bootable(name)


def _write(drive_root, data):
    os.makedirs(os.path.join(drive_root, "ventoy"), exist_ok=True)
    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh)


@pytest.mark.parametrize("value, level", [
    ("0", 0), ("2", 2), ("max", None), ("-1", None), ("", None),
])
def test_max_search_level(drive_root, value, level):
    _write(drive_root, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"},
                                    {"VTOY_MAX_SEARCH_LEVEL": value}]})
    assert VentoyConfig(drive_root).max_search_level() == level


def test_dropping_the_old_search_root_keeps_a_depth_limit_reaching_as_deep(drive_root):
    """Counted from Managed_ISOs before, from the drive root after."""
    _write(drive_root, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/Managed_ISOs"},
                                    {"VTOY_MAX_SEARCH_LEVEL": "0"}]})
    cfg = VentoyConfig(drive_root)
    assert cfg.dropped_old_defaults
    assert cfg.search_root() == "" and cfg.max_search_level() == 1


def test_no_search_level_means_unlimited(drive_root):
    assert VentoyConfig(drive_root).max_search_level() is None


def test_alias_set_read_moved_and_removed(drive_root):
    cfg = VentoyConfig(drive_root)
    cfg.set_alias("/Managed_ISOs/a.iso", "Mine")
    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/a.iso") == "Mine"

    cfg.set_alias("/Managed_ISOs/a.iso", "Renamed")
    assert [a["alias"] for a in cfg.data["menu_alias"]] == ["Renamed"]

    cfg.move_alias("/Managed_ISOs/a.iso", "/Managed_ISOs/b.iso")
    reread = VentoyConfig(drive_root)
    assert reread.alias_for("/Managed_ISOs/a.iso") == ""
    assert reread.alias_for("/Managed_ISOs/b.iso") == "Renamed"

    cfg.set_alias("/Managed_ISOs/b.iso", "")
    assert VentoyConfig(drive_root).data["menu_alias"] == []


def test_non_ascii_alias_is_written_as_utf8_and_reads_back(drive_root):
    """Ventoy reads ventoy.json as UTF-8; a \\u escape would show as itself."""
    cfg = VentoyConfig(drive_root)
    cfg.set_alias("/Managed_ISOs/a.iso", "Système Łódź")

    with open(cfg.config_file, "rb") as fh:
        raw = fh.read()
    assert "Système Łódź".encode("utf-8") in raw
    assert b"\\u" not in raw
    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/a.iso") == "Système Łódź"


def test_sync_rewrites_tracked_keeps_untracked_and_drops_missing(drive_root, managed_dir):
    """Regression: every alias under /Managed_ISOs/ was thrown away on each
    save, so a menu name given to an image VEIM does not track lasted until
    the next download finished."""
    for name in ("tracked.iso", "theirs.iso"):
        open(os.path.join(managed_dir, name), "wb").close()
    sub = os.path.join(managed_dir, "sub")
    os.makedirs(sub)
    open(os.path.join(sub, "deep.wim"), "wb").close()
    dir_entry = {"dir": "/Managed_ISOs/sub", "alias": "A folder"}
    elsewhere = {"image": "/Other/gone.iso", "alias": "Not ours to judge"}
    _write(drive_root, {"menu_alias": [
        {"image": "/Managed_ISOs/tracked.iso", "alias": "Old name"},
        {"image": "/Managed_ISOs/theirs.iso", "alias": "My own"},
        {"image": "/Managed_ISOs/sub/deep.wim", "alias": "Deep"},
        {"image": "/Managed_ISOs/deleted.iso", "alias": "Gone"},
        dir_entry,
        elsewhere,
    ]})

    cfg = VentoyConfig(drive_root)
    cfg.sync_aliases([
        {"filename": "tracked.iso", "display_name": "Arch Linux", "version": "2026.09.01"},
    ])

    entries = VentoyConfig(drive_root).data["menu_alias"]
    assert {"image": "/Managed_ISOs/tracked.iso", "alias": "Arch Linux 2026.09.01"} in entries
    assert {"image": "/Managed_ISOs/theirs.iso", "alias": "My own"} in entries
    assert {"image": "/Managed_ISOs/sub/deep.wim", "alias": "Deep"} in entries
    assert dir_entry in entries and elsewhere in entries
    images = [e.get("image") for e in entries]
    assert "/Managed_ISOs/deleted.iso" not in images
    assert images.count("/Managed_ISOs/tracked.iso") == 1

    # An update renames it.
    cfg.sync_aliases([
        {"filename": "tracked.iso", "display_name": "Arch Linux", "version": "2026.10.01"},
    ])
    assert VentoyConfig(drive_root).alias_for("/Managed_ISOs/tracked.iso") == "Arch Linux 2026.10.01"


def test_a_bom_is_read_and_the_file_kept(drive_root):
    path = os.path.join(drive_root, "ventoy", "ventoy.json")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8-sig") as fh:
        json.dump({"password": {"bootpwd": "x"}, "menu_alias": []}, fh)

    cfg = VentoyConfig(drive_root)
    cfg.set_alias("/Managed_ISOs/a.iso", "A")

    data = json.load(open(path, encoding="utf-8"))
    assert data["password"] == {"bootpwd": "x"}
    assert data["menu_alias"] == [{"image": "/Managed_ISOs/a.iso", "alias": "A"}]


@pytest.mark.parametrize("content", ["{ not json", "[1, 2]"])
def test_an_unreadable_file_is_never_written_over(drive_root, content):
    path = os.path.join(drive_root, "ventoy", "ventoy.json")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)

    cfg = VentoyConfig(drive_root)
    cfg.set_alias("/Managed_ISOs/a.iso", "A")
    cfg.sync_aliases([{"filename": "b.iso", "display_name": "B"}])

    assert cfg.unreadable and cfg.search_root() == ""
    assert open(path, encoding="utf-8").read() == content


def test_a_new_ventoy_json_holds_menu_names_and_nothing_else(drive_root):
    cfg = VentoyConfig(drive_root)
    cfg.set_alias("/Managed_ISOs/a.iso", "A")

    data = json.load(open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8"))
    assert data == {"menu_alias": [{"image": "/Managed_ISOs/a.iso", "alias": "A"}]}
    assert VentoyConfig(drive_root).search_root() == ""


OLD_THEME = {"file": "/ventoy/theme/theme.txt", "gfxmode": "1920x1080",
             "display_mode": "GUI", "ventoy_color": "#1e1e2e"}


def test_the_theme_veim_used_to_write_goes_unless_its_file_is_there(drive_root):
    _write(drive_root, {"theme": OLD_THEME, "menu_alias": []})
    assert VentoyConfig(drive_root).dropped_old_defaults
    assert "theme" not in VentoyConfig(drive_root).data

    os.makedirs(os.path.join(drive_root, "ventoy", "theme"))
    open(os.path.join(drive_root, "ventoy", "theme", "theme.txt"), "w").close()
    assert VentoyConfig(drive_root).data["theme"] == OLD_THEME


def test_a_theme_of_the_users_own_stays(drive_root):
    theme = dict(OLD_THEME, gfxmode="1024x768")
    _write(drive_root, {"theme": theme})
    cfg = VentoyConfig(drive_root)
    assert not cfg.dropped_old_defaults and cfg.data["theme"] == theme


def test_sync_keeps_fuzzy_entries(drive_root):
    fuzzy = {"image": "/Managed_ISOs/ubuntu-*.iso", "alias": "Some Ubuntu"}
    _write(drive_root, {"menu_alias": [fuzzy]})

    cfg = VentoyConfig(drive_root)
    cfg.sync_aliases([])

    assert fuzzy in cfg.data["menu_alias"]


def test_a_deleted_ventoy_json_is_not_written_back_from_memory(drive_root):
    _write(drive_root, {"password": {"bootpwd": "x"}})
    cfg = VentoyConfig(drive_root)
    os.remove(os.path.join(drive_root, "ventoy", "ventoy.json"))

    cfg.set_alias("/a.iso", "A")

    with open(os.path.join(drive_root, "ventoy", "ventoy.json"), encoding="utf-8") as fh:
        assert json.load(fh) == {"menu_alias": [{"image": "/a.iso", "alias": "A"}]}


@pytest.mark.parametrize("control, root, level, trash", [
    ([{"VTOY_DEFAULT_SEARCH_ROOT": "ISO"}], "", None, True),           # no leading "/"
    ([{"VTOY_MAX_SEARCH_LEVEL": 2}], "", None, True),                  # not a string
    ([{"VTOY_MAX_SEARCH_LEVEL": "1"}, {"VTOY_MAX_SEARCH_LEVEL": "3"}], "", 3, True),  # last wins
    ([{"VTOY_FILT_TRASH_DIR": "0"}], "", None, False),
    ([{"VTOY_FILT_TRASH_DIR": " 0"}], "", None, True),                 # exactly "0" only
    ([{"VTOY_MENU_TIMEOUT": "5", "VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}], "", None, True),  # first key
])
def test_control_options_are_read_the_way_ventoy_reads_them(drive_root, control, root, level, trash):
    _write(drive_root, {"control": control})
    cfg = VentoyConfig(drive_root)
    assert (cfg.search_root(), cfg.max_search_level(), cfg.filters_trash()) == (root, level, trash)


# ------------------------------------------- settings that follow an update

OLD, NEW = "/Managed_ISOs/old.iso", "/Managed_ISOs/new.iso"


def test_every_entry_naming_an_image_follows_it(drive_root):
    def settings(path):
        return {
            "persistence": [{"image": path, "backend": "/p.dat"}],
            "auto_install_uefi": [{"image": path, "template": ["/a.cfg", "/b.cfg"]}],
            "injection": [{"image": path, "archive": "/i.tar.gz"}],
            "conf_replace": [{"iso": path, "org": "/boot/grub.cfg", "new": "/g.cfg"}],
            "dud": [{"image": path, "dud": ["/d.iso"]}],
            "password": {"bootpwd": "x", "menupwd": [{"file": path, "pwd": "y"}]},
            "menu_tip": {"left": "10%", "tips": [{"image": path, "tip1": "t"}]},
            "auto_memdisk": ["/other.iso", path],
            "image_list": ["/first.iso", path, "/last.iso"],
            "control_legacy": [{"VTOY_DEFAULT_IMAGE": path}],
            "menu_alias": [{"image": path, "alias": "Mine"}],
        }
    _write(drive_root, settings(OLD))
    cfg = VentoyConfig(drive_root)

    assert cfg.move_alias(OLD, NEW, keep_existing=True) == ""

    assert VentoyConfig(drive_root).data == settings(NEW)


def test_an_entry_the_new_name_already_has_is_kept(drive_root):
    _write(drive_root, {
        "persistence": [{"image": OLD, "backend": "/old.dat"}, {"image": NEW, "backend": "/new.dat"}],
        "injection": [{"image": OLD, "archive": "/i.zip"}],
        "image_list": [OLD, NEW],
        "menu_alias": [],
    })
    VentoyConfig(drive_root).move_alias(OLD, NEW, keep_existing=True)

    data = VentoyConfig(drive_root).data
    assert data["persistence"] == [{"image": OLD, "backend": "/old.dat"},
                                   {"image": NEW, "backend": "/new.dat"}]
    assert data["injection"] == [{"image": NEW, "archive": "/i.zip"}]
    assert data["image_list"] == [OLD, NEW]


def test_a_file_that_went_along_is_followed_when_told_so(drive_root):
    """custom_boot names the .vcfg as well as the image."""
    entry = {"custom_boot": [{"file": OLD, "vcfg": OLD + ".vcfg"}]}
    _write(drive_root, entry)
    VentoyConfig(drive_root).move_alias(OLD, NEW, keep_existing=True)
    assert VentoyConfig(drive_root).data["custom_boot"] == [{"file": NEW, "vcfg": OLD + ".vcfg"}]
    _write(drive_root, entry)
    VentoyConfig(drive_root).move_alias(OLD, NEW, keep_existing=True, beside=(".vcfg",))
    assert VentoyConfig(drive_root).data["custom_boot"] == [{"file": NEW, "vcfg": NEW + ".vcfg"}]


def test_a_pattern_is_nobodys_single_image(drive_root):
    _write(drive_root, {"persistence": [{"image": "/Managed_ISOs/*ld.iso", "backend": "/p"}]})
    VentoyConfig(drive_root).move_alias(OLD, NEW, keep_existing=True)
    assert VentoyConfig(drive_root).data["persistence"][0]["image"] == "/Managed_ISOs/*ld.iso"


# ------------------------------------------------ keys for one boot mode

def test_names_go_into_the_per_mode_lists_there_are(drive_root, managed_dir):
    open(os.path.join(managed_dir, "a.iso"), "wb").close()
    _write(drive_root, {"menu_alias_uefi": [
        {"image": "/Managed_ISOs/a.iso", "alias": "Old"},
        {"image": "/Managed_ISOs/gone.iso", "alias": "Gone"},
        {"image": "/x.iso", "alias": "Theirs"}]})
    cfg = VentoyConfig(drive_root)
    assert cfg.alias_for("/x.iso") == "Theirs"

    cfg.sync_aliases([{"filename": "a.iso", "display_name": "Arch", "version": "2"}])
    cfg.set_alias("/y.iso", "Mine")

    data = VentoyConfig(drive_root).data
    arch = {"image": "/Managed_ISOs/a.iso", "alias": "Arch 2"}
    mine = {"image": "/y.iso", "alias": "Mine"}
    assert data["menu_alias_uefi"] == [{"image": "/x.iso", "alias": "Theirs"}, arch, mine]
    assert data["menu_alias"] == [arch, mine]
    assert "menu_alias_legacy" not in data


# --------------------------------------------------- what the menu leaves out

@pytest.mark.parametrize("settings, words", [
    ({}, None),
    ({"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]}, ["only in /ISO"]),
    ({"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/managed_isos/"}, {"VTOY_THEME": "x"}]}, None),
    ({"control": [{"VTOY_MAX_SEARCH_LEVEL": "0"}]}, ["how deep"]),
    ({"control": [{"VTOY_MAX_SEARCH_LEVEL": "1"}]}, None),
    ({"control": [{"VTOY_FILE_FLT_ISO": "1"}]}, [".iso file"]),
    ({"control": [{"VTOY_FILE_FLT_WIM": "1"}]}, None),
    ({"control_uefi": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]}, ["only in /ISO", "UEFI mode"]),
    ({"image_list": ["/x.iso"]}, ["image_list"]),
    ({"image_list": []}, ["image_list"]),
    ({"image_list": [OLD]}, None),
    ({"image_list": ["/Managed_ISOs/***.iso"]}, None),
    ({"image_list": ["/Managed_ISOs/*.iso"]}, ["image_list"]),       # one character each
    ({"image_list": ["/managed_isos/old.iso"]}, ["image_list"]),     # case counts here
    ({"image_blacklist": [OLD]}, ["image_blacklist"]),
    ({"image_blacklist": ["/x.iso"]}, None),
    ({"image_list": ["/x.iso"], "image_blacklist": ["/x.iso"]}, None),   # the last one wins
    ({"image_list": [OLD], "image_list_aa64": []}, ["image_list", "ARM64"]),
])
def test_why_an_image_is_not_in_the_boot_menu(drive_root, settings, words):
    _write(drive_root, settings)
    problem = VentoyConfig(drive_root).menu_problem(OLD)
    assert bool(problem) == bool(words), problem
    assert all(w in problem for w in words or [])


def test_showing_an_image_adds_it_to_the_lists_there_are(drive_root):
    _write(drive_root, {"image_list": ["/x.iso"], "image_list_uefi": [OLD]})
    cfg = VentoyConfig(drive_root)
    assert cfg.show(OLD) == ""
    data = VentoyConfig(drive_root).data
    assert data["image_list"] == ["/x.iso", OLD] and data["image_list_uefi"] == [OLD]


def test_showing_an_image_never_starts_a_list(drive_root):
    """An image_list hides everything it does not name."""
    _write(drive_root, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]})
    assert "only in /ISO" in VentoyConfig(drive_root).show(OLD)
    assert VentoyConfig(drive_root).data == {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]}


def test_plugins_naming_an_image_are_told_in_words(drive_root):
    _write(drive_root, {
        "persistence_uefi": [{"image": OLD, "backend": "/p.dat"}],
        "persistence": [{"image": OLD, "backend": "/p.dat"}],
        "password": {"menupwd": [{"file": "/Managed_ISOs/ol*.iso", "pwd": "y"}]},
        "injection": [{"image": NEW, "archive": "/i.zip"}],
        "menu_alias": [{"image": OLD, "alias": "Mine"}],
    })
    assert VentoyConfig(drive_root).plugins_naming(OLD) == ["persistence", "password"]


# ----------------------------------------------------------- failed writes

def test_a_failed_write_is_reported_and_not_shown_as_done(drive_root, monkeypatch):
    _write(drive_root, {"menu_alias": [{"image": OLD, "alias": "Before"}]})
    cfg = VentoyConfig(drive_root)

    def refuse(src, dst):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr("src.core.ventoy_config.os.replace", refuse)

    assert cfg.set_alias(OLD, "After") == "Could not write ventoy.json: Access is denied."
    assert cfg.alias_for(OLD) == "Before"
    assert os.listdir(os.path.join(drive_root, "ventoy")) == ["ventoy.json"], "a .tmp was left"


def test_nothing_is_created_under_a_drive_that_is_gone(tmp_path):
    root = str(tmp_path / "usb")
    assert VentoyConfig(root).set_alias(OLD, "A")
    assert not os.path.exists(root)


def test_a_file_held_for_a_moment_is_not_a_damaged_one(drive_root, monkeypatch):
    """Regression: a scanner or an editor holding ventoy.json made VEIM refuse
    to write menu names."""
    import builtins
    _write(drive_root, {"menu_alias": []})
    real, held = builtins.open, [True]

    def once(path, *args, **kwargs):
        if str(path).endswith("ventoy.json") and held:
            held.pop()
            raise PermissionError(13, "in use")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", once)

    assert not VentoyConfig(drive_root).unreadable


def test_a_file_held_for_a_moment_is_written_all_the_same(drive_root, monkeypatch):
    _write(drive_root, {"menu_alias": []})
    real, held = os.replace, [True, True]

    def swap(src, dst):
        if held:
            held.pop()
            raise PermissionError(13, "Access is denied")
        real(src, dst)
    monkeypatch.setattr("src.core.ventoy_config.os.replace", swap)

    assert VentoyConfig(drive_root).set_alias(OLD, "A") == ""
    assert VentoyConfig(drive_root).alias_for(OLD) == "A"


def test_names_that_are_right_already_are_not_written_again(drive_root, managed_dir):
    open(os.path.join(managed_dir, "a.iso"), "wb").close()
    cfg = VentoyConfig(drive_root)
    items = [{"filename": "a.iso", "display_name": "Arch", "version": "2"}]
    cfg.sync_aliases(items)
    before = os.stat(cfg.config_file).st_mtime_ns
    os.utime(cfg.config_file, ns=(before - 10**10, before - 10**10))

    assert cfg.sync_aliases(items) == ""

    assert os.stat(cfg.config_file).st_mtime_ns == before - 10**10

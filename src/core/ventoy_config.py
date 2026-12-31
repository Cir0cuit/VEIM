import json
import os
import time
from typing import Callable, Dict, Iterator, List, Any, Optional, Tuple
from src.core.logger import log

# What Ventoy lists in its boot menu. A ".vtoy" file is a virtual disk renamed
# so Ventoy boots it whole ("win11.vhd.vtoy"). These are Ventoy's facts, kept
# here because this module imports nothing of VEIM's but the logger, so the
# downloader, the inventory and the views can all use them.
BOOTABLE_EXTS = (".iso", ".wim", ".img", ".vhd", ".vhdx", ".efi", ".vtoy")

# What VEIM up to 1.1.2 wrote into every ventoy.json: a theme file it never put
# on the drive, and a fixed 1920x1080 that some machines cannot display.
OLD_DEFAULT_THEME = {
    "file": "/ventoy/theme/theme.txt",
    "gfxmode": "1920x1080",
    "display_mode": "GUI",
    "ventoy_color": "#1e1e2e",
}

# The folders VEIM keeps images in. An alias pointing into one at a file that
# is gone is VEIM's leftover; anywhere else it is somebody else's business.
OWN_FOLDERS = ("/Managed_ISOs/",)

# Any key of ventoy.json can be written a second time for one way of booting,
# as "menu_alias_uefi". In that mode Ventoy then reads that one and ignores the
# plain key altogether.
BOOT_MODES = {"legacy": "Legacy BIOS", "uefi": "UEFI", "ia32": "32-bit UEFI",
              "aa64": "ARM64 UEFI", "mips": "MIPS UEFI"}

# The "control" option that hides a whole kind of image when it is "1".
_KIND_FILTERS = {".iso": "ISO", ".wim": "WIM", ".efi": "EFI", ".img": "IMG",
                 ".vhd": "VHD", ".vhdx": "VHD", ".vtoy": "VTOY"}

# What the plugins that can name an image do for it, in words.
_PLUGIN_NAMES = {
    "persistence": "persistence", "password": "password", "auto_install": "auto install",
    "injection": "file injection", "conf_replace": "boot file replacement",
    "dud": "driver disk", "menu_tip": "menu tip", "menu_class": "menu icon",
    "auto_memdisk": "memdisk mode", "custom_boot": "custom boot", "control": "default image",
    "image_list": "image list", "image_blacklist": "hidden images",
}


# In front of the names of automated installers. Not a folder of their own:
# Ventoy's menu is one flat list unless it is told otherwise.
ERASES_MARK = "[AUTO INSTALLER - ERASES DISK]"


def menu_name(item: Dict[str, Any]) -> str:
    """The boot-menu name of a tracked ISO: "Linux Mint Cinnamon 22.3"."""
    name = item.get("display_name") or item.get("filename", "")
    version = item.get("version", "")
    name = f"{name} {version}" if version and version != "Unknown" else name
    return f"{ERASES_MARK} {name}" if item.get("erases") else name


def is_bootable(name: str) -> bool:
    return name.lower().endswith(BOOTABLE_EXTS)


def path_matches(pattern: str, image_path: str) -> bool:
    """Whether a path in ventoy.json names `image_path`, compared as Ventoy
    does: case and all, with a "*" standing for exactly one character."""
    return (len(pattern) == len(image_path)
            and all(p in ("*", c) for p, c in zip(pattern, image_path)))


def read_shared(path: str, encoding: str) -> str:
    """The text of a file on the drive that other programs open too.

    A virus scanner or an editor holding it for a moment is not a damaged
    file, and taking it for one would stop VEIM from writing at all.
    """
    tries = 3
    while True:
        tries -= 1
        try:
            with open(path, "r", encoding=encoding) as f:
                return f.read()
        except OSError as e:
            if not tries or isinstance(e, FileNotFoundError):
                raise
            time.sleep(0.05)


def _swap_in(tmp: str, path: str):
    """os.replace, tried again for a moment: Windows refuses it while a virus
    scanner or an editor has either file open."""
    tries = 4
    while True:
        tries -= 1
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if not tries:
                raise
            time.sleep(0.05)


def write_whole(path: str, data: Any):
    """Write JSON beside `path` and swap it in, so a stick pulled mid-write
    leaves the old file whole, not half of the new one. Leaves nothing behind
    when it fails, and makes no folder but the one the file is in: with the
    drive gone, its mount point must not fill up on the computer's own disk."""
    if not os.path.isdir(os.path.dirname(path)):
        os.mkdir(os.path.dirname(path))
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        _swap_in(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def reason_of(e: Exception) -> str:
    """What an exception says went wrong, without the path and the number."""
    return getattr(e, "strerror", None) or str(e)


class VentoyConfig:
    def __init__(self, ventoy_root: str):
        self.ventoy_root = ventoy_root
        self.config_dir = os.path.join(ventoy_root, "ventoy")
        self.config_file = os.path.join(self.config_dir, "ventoy.json")
        # Menu names are all VEIM writes. Everything else - where Ventoy
        # looks, how it looks - is the user's to set, and by default Ventoy
        # searches the whole drive, so an image boots wherever it was put.
        self.data: Dict[str, Any] = {"menu_alias": []}
        # A ventoy.json that is there but cannot be read holds somebody's
        # settings - a password, persistence, a theme - that VEIM cannot see.
        # Writing over it would replace all of them with VEIM's defaults.
        self.unreadable = False
        # Set when load() took out what VEIM up to 1.1.2 imposed; see
        # _drop_old_defaults.
        self.dropped_old_defaults = False
        self.load()

    def load(self):
        """Read ventoy.json from the drive.

        Called again before every change, not only on opening: VentoyPlugson
        or an editor may have changed the file since, and writing back what
        was read an hour ago would undo that.
        """
        content = ""
        if os.path.exists(self.config_file):
            try:
                # utf-8-sig: Notepad and PowerShell write UTF-8 with a BOM.
                content = read_shared(self.config_file, "utf-8-sig").strip()
                if content:
                    data = json.loads(content)
                    if not isinstance(data, dict):
                        raise ValueError("the top level is not an object")
                    self.data, self.unreadable = data, False
                    log.debug(f"Loaded existing ventoy.json from {self.config_file}")
                    self.dropped_old_defaults |= self._drop_old_defaults()
                    return
            except Exception as e:
                self.unreadable = True
                log.warning(f"Could not parse ventoy.json, leaving it untouched: {e}")
                return
        # Deleted or emptied since it was last read: no settings, not the old ones.
        self.data, self.unreadable = {"menu_alias": []}, False

    def _drop_old_defaults(self) -> bool:
        """Take out what VEIM up to 1.1.2 wrote into ventoy.json on its own account.

        Its VTOY_DEFAULT_SEARCH_ROOT of /Managed_ISOs hid every image anywhere
        else on the drive. Its theme named a file VEIM never put there and
        forced a resolution. Only those exact values are VEIM's: a search
        root set to another folder, or a theme whose file is on the drive,
        is the user's, and stays.
        """
        dropped = False
        control = self.data.get("control")
        if isinstance(control, list):
            kept = [e for e in control
                    if not (isinstance(e, dict) and list(e) == ["VTOY_DEFAULT_SEARCH_ROOT"]
                            and str(e["VTOY_DEFAULT_SEARCH_ROOT"]).rstrip("/").lower()
                            == "/managed_isos")]
            if len(kept) != len(control):
                # A depth limit counted from Managed_ISOs is now counted from
                # the drive root, one level further up: keep it reaching as deep.
                for entry in kept:
                    level = entry.get("VTOY_MAX_SEARCH_LEVEL") if isinstance(entry, dict) else None
                    if isinstance(level, str) and level.strip().isdigit():
                        entry["VTOY_MAX_SEARCH_LEVEL"] = str(int(level) + 1)
                if kept:
                    self.data["control"] = kept
                else:
                    del self.data["control"]
                log.info("Removed the Managed_ISOs search root: Ventoy searches the whole drive.")
                dropped = True
        if (self.data.get("theme") == OLD_DEFAULT_THEME
                and not self._file_exists(OLD_DEFAULT_THEME["file"])):
            del self.data["theme"]
            log.info("Removed the default theme VEIM used to write, whose file is not on the drive.")
            dropped = True
        return dropped

    def _modes(self) -> List[str]:
        """The ways of booting worth telling apart: "" for what the plain keys
        say, and each mode ventoy.json has a key of its own for."""
        return [""] + [mode for mode in BOOT_MODES
                       if any(str(key).endswith("_" + mode) for key in self.data)]

    def _plugin(self, name: str, mode: str = "") -> Any:
        """A top-level entry as Ventoy reads it when started in `mode`."""
        own = f"{name}_{mode}"
        return self.data[own] if mode and own in self.data else self.data.get(name)

    def _control(self, name: str, mode: str = "") -> Optional[str]:
        """A "control" option as Ventoy reads it: only string values, only the
        first key of each entry, and the last occurrence wins."""
        value = None
        control = self._plugin("control", mode)
        for entry in control if isinstance(control, list) else []:
            if isinstance(entry, dict) and entry and next(iter(entry)) == name:
                if isinstance(entry[name], str):
                    value = entry[name]
        return value

    def search_root(self, mode: str = "") -> str:
        """The one directory Ventoy is told to look in, or "" if it looks everywhere.

        VEIM sets none; this is a search root the user chose in their own
        ventoy.json. Ventoy ignores one that does not start with "/".
        """
        if self.unreadable:
            return ""
        root = self._control("VTOY_DEFAULT_SEARCH_ROOT", mode) or ""
        return root if root.startswith("/") else ""

    def max_search_level(self, mode: str = "") -> Optional[int]:
        """How many folders deep Ventoy looks below its search root; None for all.

        Level 0 is the search root's own files. Anything but a whole number
        ("max", say) leaves the search unlimited, as it does for Ventoy.
        """
        level = self._control("VTOY_MAX_SEARCH_LEVEL", mode)
        return int(level) if level is not None and level.isdigit() else None

    def filters_trash(self) -> bool:
        """Whether Ventoy skips trash folders - its default, unless
        VTOY_FILT_TRASH_DIR is "0"."""
        return self._control("VTOY_FILT_TRASH_DIR") != "0"

    def filters_dot_underscore(self) -> bool:
        """Whether Ventoy skips macOS "._" files: only when asked to."""
        return self._control("VTOY_FILT_DOT_UNDERSCORE_FILE") == "1"

    # -- what the boot menu lists ------------------------------------------

    def folder_problem(self, folder: str) -> str:
        """Why Ventoy does not look in `folder` ("/Managed_ISOs"), "" when it does."""
        return self._in_every_mode(lambda mode: self._folder_problem(folder, mode))

    def menu_problem(self, image_path: str) -> str:
        """Why the user's own settings keep an image out of the boot menu, ""
        when they do not. Goes by what was last read from the drive."""
        folder = image_path.rsplit("/", 1)[0]
        return self._in_every_mode(lambda mode: self._folder_problem(folder, mode)
                                   or self._image_problem(image_path, mode))

    def _in_every_mode(self, problem: Callable[[str], str]) -> str:
        if self.unreadable:
            return ""           # nothing is known; Ventoy may well read it
        found = {mode: problem(mode) for mode in self._modes()}
        if found[""]:
            return found[""]
        for mode, text in found.items():
            if text:
                return f"{text[:-1]} when it is started in {BOOT_MODES[mode]} mode."
        return ""

    def _folder_problem(self, folder: str, mode: str) -> str:
        root = self.search_root(mode).rstrip("/")
        parts = [p for p in folder.split("/") if p]
        above = [p for p in root.split("/") if p]
        # The file systems a stick has ignore case, whoever opens the folder.
        if [p.lower() for p in parts[:len(above)]] != [p.lower() for p in above]:
            return f"ventoy.json tells Ventoy to look only in {root}."
        level = self.max_search_level(mode)
        if level is not None and len(parts) - len(above) > level:
            return (f"ventoy.json limits how deep Ventoy looks to {level} "
                    f"folder{'s' if level != 1 else ''}, which leaves out {folder}.")
        return ""

    def _image_problem(self, image_path: str, mode: str) -> str:
        kind = _KIND_FILTERS.get(os.path.splitext(image_path)[1].lower())
        if kind and self._control(f"VTOY_FILE_FLT_{kind}", mode) == "1":
            return f"ventoy.json tells Ventoy to leave out every .{kind.lower()} file."
        # Ventoy keeps one list, and the one it reads last wins: the mode's own
        # keys come first, then the plain ones the mode does not replace.
        names = ("image_list", "image_blacklist")
        own = [k for k in self.data if mode and k in [f"{n}_{mode}" for n in names]]
        plain = [k for k in self.data if k in names and f"{k}_{mode}" not in own]
        lists = [k for k in own + plain if isinstance(self.data[k], list)]
        if not lists:
            return ""
        listed = self._lists(lists[-1], image_path)
        if lists[-1].startswith("image_blacklist"):
            return "The image_blacklist in ventoy.json hides it from Ventoy." if listed else ""
        return "" if listed else ("Ventoy shows only the images in the image_list of ventoy.json, "
                                  "and this one is not in it.")

    def _lists(self, key: str, image_path: str) -> bool:
        return any(isinstance(entry, str) and path_matches(entry, image_path)
                   for entry in self.data[key])

    def unlisted(self, image_path: str) -> bool:
        """Whether Ventoy leaves the image out and show() has a list to add it to."""
        return bool(self.menu_problem(image_path)) and any(
            not self._lists(key, image_path) for key in self._own_keys("image_list"))

    def show(self, *image_paths: str) -> str:
        """Add images to every image_list the user has. Never starts one:
        that would hide everything else on the drive. "" when Ventoy lists them
        after that, else why not."""
        self.load()
        if self.unreadable:
            return self._unreadable_text()
        changed = False
        for key in self._own_keys("image_list"):
            for image_path in image_paths:
                if not self._lists(key, image_path):
                    self.data[key].append(image_path)
                    changed = True
        problems = [self.save()] if changed else []
        problems += [self.menu_problem(image_path) for image_path in image_paths]
        return next(filter(None, problems), "")

    def plugins_naming(self, image_path: str) -> List[str]:
        """What ventoy.json sets for this one image, in words ("persistence",
        "password"). Its menu name is not among them: VEIM shows that itself."""
        def names(value) -> bool:
            if isinstance(value, str):
                return path_matches(value, image_path)
            if isinstance(value, dict):
                return any(names(v) for v in value.values())
            return isinstance(value, list) and any(names(v) for v in value)

        found = []
        for key, value in self.data.items():
            name = next((n for n in _PLUGIN_NAMES
                         if key == n or key in [f"{n}_{m}" for m in BOOT_MODES]), "")
            if name and names(value) and _PLUGIN_NAMES[name] not in found:
                found.append(_PLUGIN_NAMES[name])
        return found

    # -- menu names --------------------------------------------------------

    def _own_keys(self, name: str) -> List[str]:
        """`name` and its per-mode twins, as far as ventoy.json has them as lists."""
        return [key for key in [name] + [f"{name}_{mode}" for mode in BOOT_MODES]
                if isinstance(self.data.get(key), list)]

    def _alias_keys(self) -> Iterator[str]:
        """Every menu_alias list a name has to be in. The plain one is VEIM's
        to start; one for a single boot mode is only ever the user's."""
        yield "menu_alias"
        yield from (key for key in self._own_keys("menu_alias") if key != "menu_alias")

    def _aliases(self, key: str = "menu_alias") -> list:
        aliases = self.data.get(key)
        return aliases if isinstance(aliases, list) else []

    def alias_for(self, image_path: str) -> str:
        """The boot-menu name given to `image_path` ("/Managed_ISOs/x.iso"), or ""."""
        for key in self._alias_keys():
            for entry in self._aliases(key):
                if isinstance(entry, dict) and entry.get("image") == image_path:
                    return str(entry.get("alias", ""))
        return ""

    def set_alias(self, image_path: str, alias: str) -> str:
        """Name an image in the boot menu; an empty alias removes the entry.
        Returns "" or why it could not be written."""
        self.load()
        changed = False
        for key in list(self._alias_keys()):
            kept = [a for a in self._aliases(key)
                    if not (isinstance(a, dict) and a.get("image") == image_path)]
            if alias:
                kept.append({"image": image_path, "alias": alias})
            if kept != self._aliases(key):
                self.data[key], changed = kept, True
        return self.save() if changed else ""

    def mentions(self, path: str) -> bool:
        """Whether anything in ventoy.json, as it was last read, goes by this
        file or folder. One that could not be read may."""
        def names(value) -> bool:
            if isinstance(value, str):
                return path in value
            if isinstance(value, dict):
                return any(names(v) for v in value.values())
            return isinstance(value, list) and any(names(v) for v in value)
        return self.unreadable or names(self.data)

    def move_alias(self, old_path: str, new_path: str, keep_existing: bool = False,
                   beside: Tuple[str, ...] = (), reread: bool = True) -> str:
        """Let everything ventoy.json says about a file, or a whole folder,
        follow it when it moves: its menu name, and its persistence, auto
        install, injection, password and every other plugin entry.

        With `keep_existing`, a list that already has an entry for the new path
        keeps that one, and the old entry stays as it is beside it. `beside`
        names files that went along, by what their names add to the image's
        (".vcfg"): an entry can name one of those as well. Without `reread`
        the file has only just been read.
        Returns "" or why it could not be written.
        """
        if reread:
            self.load()
        if self.unreadable:
            return self._unreadable_text()

        moved = {old_path + ending: new_path + ending for ending in ("",) + beside}

        def follow(value):
            if isinstance(value, str):
                if value in moved:
                    return moved[value]
                if value.startswith(old_path + "/"):
                    return new_path + value[len(old_path):]
                return value
            if isinstance(value, list):
                return [v if keep_existing and taken(v, value) else follow(v) for v in value]
            if isinstance(value, dict):
                return {k: follow(v) for k, v in value.items()}
            return value

        def taken(entry, siblings) -> bool:
            if entry == old_path:
                return new_path in siblings
            return isinstance(entry, dict) and any(
                isinstance(other, dict) and other.get(field) == new_path
                for field, named in entry.items() if named == old_path for other in siblings)

        data = follow(self.data)
        if data == self.data:
            return ""
        self.data = data
        return self.save()

    def _file_exists(self, image_path: str) -> bool:
        return os.path.exists(os.path.join(self.ventoy_root, *image_path.strip("/").split("/")))

    def sync_aliases(self, managed_items: List[Dict[str, Any]]) -> str:
        """Name every tracked ISO in the boot menu, and leave the rest alone.

        managed_items: inventory records, with 'filename', 'display_name' and
        'version', and 'erases' for an automated installer. A tracked ISO is named for what it is - distro, edition,
        version, "Linux Mint Cinnamon 22.3" - and renamed with every update;
        there is no choosing its name. Every other entry - a name the user
        gave an image VEIM does not track, a "dir" entry, a path outside
        VEIM's folders - is somebody's choice and is kept, unless it points
        into VEIM's own folders at a file that is no longer there.
        Returns "" or why it could not be written.
        """
        self.load()
        tracked = {
            f"/Managed_ISOs/{item['filename']}": menu_name(item)
            for item in managed_items if item.get("filename")
        }

        def keep(entry) -> bool:
            if not isinstance(entry, dict) or "image" not in entry:
                return True
            image = str(entry["image"])
            if image in tracked:
                return False
            # A "*" is Ventoy's fuzzy match, not a file that could be missing.
            return ("*" in image or not image.startswith(OWN_FOLDERS)
                    or self._file_exists(image))

        # Opening the drive took VEIM's old defaults out, and load() does so
        # again each time until a save has put that on the drive.
        changed = self.dropped_old_defaults
        for key in list(self._alias_keys()):
            names = [a for a in self._aliases(key) if keep(a)] + [
                {"image": image, "alias": alias} for image, alias in tracked.items()
            ]
            if names != self._aliases(key):
                self.data[key], changed = names, True
        # Not a write per window focus: a stick wears, and is slow.
        return self.save() if changed or self.unreadable else ""

    @staticmethod
    def _unreadable_text() -> str:
        return ("ventoy.json on this drive could not be read, so VEIM left it alone: "
                "names and settings in the boot menu were not updated.")

    def save(self) -> str:
        """Write ventoy.json. Returns "" or one sentence about why it could not."""
        if self.unreadable:
            log.warning(f"Not writing {self.config_file}: it could not be read, "
                        "and saving would discard its settings.")
            return self._unreadable_text()
        try:
            # Ventoy reads ventoy.json as UTF-8 and would show an escape as typed.
            write_whole(self.config_file, self.data)
            self.dropped_old_defaults = False
            log.debug(f"Saved ventoy.json to {self.config_file}")
            return ""
        except Exception as e:
            log.error(f"Failed to save ventoy.json: {e}")
            # What is on the drive is what counts, not what did not get there.
            self.load()
            return f"Could not write ventoy.json: {reason_of(e)}."

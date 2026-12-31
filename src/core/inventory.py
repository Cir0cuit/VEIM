import contextlib
import functools
import json
import os
import re
import stat
import threading
import time
from dataclasses import asdict, dataclass, replace
from typing import Callable, Dict, FrozenSet, List, Optional, Any, Set, Tuple
from src.core import definitions
from src.core.cautions import caution_for
from src.core.definitions import identify
from src.core.recipe_base import IsoIdentity, version_key
from src.core.logger import log
from src.core.ventoy_config import (
    VentoyConfig, is_bootable, read_shared, reason_of, write_whole)

# Where VEIM keeps what it downloads and updates, and nothing else: Ventoy
# searches the whole drive, and anything VEIM does not manage belongs in the
# root. See InventoryManager.tidy_managed.
MANAGED_DIRNAME = "Managed_ISOs"
INVENTORY_FILENAME = "veim_inventory.json"
# A file still being written: VEIM's own downloads (resumed from where they
# stopped), a browser's, or a save swapped in when done. Never touched.
IN_FLIGHT_SUFFIXES = (".part", ".unpacking", ".tmp", ".crdownload", ".download", ".partial")
# A file that has changed this recently may still be arriving - copied in by
# Explorer, say, which writes the final name from the first byte.
SETTLE_SECONDS = 60
# What a download records about its partial file is beside it under the same
# name with this in place of ".part".
PART_RECORD = ".meta.part"
# What Windows and macOS put in any folder they open, and put back if moved.
OS_LITTER = {".ds_store", "thumbs.db", "desktop.ini"}
# A folder holding a file whose name starts with this is skipped by Ventoy,
# with everything below it (a ".ventoyignore.txt" from Notepad counts too).
IGNORE_MARKER = ".ventoyignore"
# Ventoy's own helpers for its WIM and VHD boot plugins: .img files Ventoy
# never lists, and that those plugins stop working without.
VENTOY_HELPERS = {"ventoy_wimboot.img", "ventoy_vhdboot.img"}
# Files Ventoy looks for beside an image, under the image's whole name plus an
# ending: a boot configuration of its own, and the checksum it can compare the
# image with at boot. They mean nothing anywhere else.
VCFG = ".vcfg"
CHECKSUM_SUFFIXES = (".md5", ".sha1", ".sha256", ".sha512")
COMPANION_SUFFIXES = (VCFG,) + CHECKSUM_SUFFIXES


def _is_trash(dirname: str) -> bool:
    """A trash folder, which Ventoy skips unless VTOY_FILT_TRASH_DIR is "0".
    Compared as Ventoy compares, case and all: ".Trash-1000" is listed."""
    return (dirname.startswith(".trash-") or dirname == ".Trashes"
            or dirname.startswith("$RECYCLE.BIN"))

# Reserved entry in the inventory file. Every other entry is a record, and a
# reader that predates this one skips anything that is not a dict.
EXCLUDED_KEY = "_excluded"
# Reserved too: the newest definitions that have sorted this drive. Older ones
# - a VEIM falling back to its bundled copy, a rolled-back release, another
# computer - may not recognise what newer ones adopted, and must not take that
# for something to drop from the inventory and move out of Managed_ISOs.
DEFINITIONS_KEY = "_definitions"
# Reserved too, and lists for the same reason: what an update has still to do.
# Old ISOs it could not delete, each as [filename, size, time, filename of the
# new one]; files whose settings could not follow them, as [old path, new path];
# and ISOs deleted to make room for a download that has not arrived, as
# [filename, distro, flavor].
TO_DELETE_KEY = "_to_delete"
MOVED_KEY = "_moved"
MADE_ROOM_KEY = "_made_room"
# VEIM up to 1.3 drops all three when it writes the inventory, and with them
# what it does not know of a record: that the user keeps this version, say,
# which the next Update All would then delete. So there is a second copy, in a
# file whose ending makes every version leave it where it is. NOTED_KEY in the
# inventory says that whoever wrote that wrote this one too. An inventory
# without it is an older version's, and is completed from here.
NOTES_FILENAME = "veim_notes.part"
NOTED_KEY = "_noted"

NOT_CONNECTED = "The drive is not connected any more, so nothing was changed on it."
UNREADABLE = (f"{INVENTORY_FILENAME} on this drive could not be read, so VEIM does not know "
              "what it manages there and changed nothing.")


# Fields of a record that are written only when set, so a drive that uses none
# of them keeps the file every earlier version wrote.
OPTIONAL_FIELDS = ("digest", "digest_is_own", "verified_at", "damaged", "held", "skipped_version")
# What the user has said about an ISO, and what is known of its file. A digest
# alone is not worth a second copy.
USER_MARKS = ("held", "skipped_version")
FILE_MARKS = ("digest", "digest_is_own", "verified_at", "damaged")


@dataclass(eq=False)
class InventoryItem:
    key: str
    flavor_id: str
    display_name: str
    version: str
    filename: str
    size_bytes: int = 0
    sha256: str = ""
    url: str = ""
    installed_at: str = ""
    # From here on the OPTIONAL_FIELDS.
    digest: str = ""            # SHA-256 of the image itself, as it was written
    # And that is only what VEIM found in a file from elsewhere when it first
    # read it. It tells whether the file has changed since, not whether it was
    # right to begin with.
    digest_is_own: bool = False
    verified_at: str = ""       # when the file was last read back and matched it
    damaged: bool = False       # when it was last read back, it did not match
    held: bool = False          # the user keeps this version
    skipped_version: str = ""   # the one newer version the user does not want

    def __post_init__(self):
        self.installed_at = self.installed_at or time.strftime("%Y-%m-%d %H:%M:%S")

    @property
    def size_mb(self) -> float:
        return round(self.size_bytes / (1024 * 1024), 1)

    @property
    def expected_digest(self) -> str:
        """The SHA-256 the file on the drive should have, "" when unknown.

        A release published inside a .zip carries the archive's checksum in
        `sha256`; the image unpacked from it never matches that.
        """
        zipped = re.search(r"\.zip($|[/?#])", self.url, re.IGNORECASE)
        return self.digest or ("" if zipped else self.sha256)

    @property
    def vouched_digest(self) -> str:
        """expected_digest, as far as the project stands behind it."""
        return "" if self.digest_is_own else self.expected_digest

    def to_dict(self) -> Dict[str, Any]:
        """The record as the inventory file holds it: the fields, in order."""
        return {k: v for k, v in asdict(self).items() if v or k not in OPTIONAL_FIELDS}

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> 'InventoryItem':
        return InventoryItem(
            key=d.get("key", ""),
            flavor_id=d.get("flavor_id", ""),
            display_name=d.get("display_name", d.get("key", "Unknown")),
            version=d.get("version", "Unknown"),
            filename=d.get("filename", ""),
            size_bytes=d.get("size_bytes", 0),
            sha256=d.get("sha256", ""),
            url=d.get("url", ""),
            installed_at=d.get("installed_at", ""),
            digest=str(d.get("digest") or ""),
            digest_is_own=d.get("digest_is_own") is True,
            verified_at=str(d.get("verified_at") or ""),
            damaged=d.get("damaged") is True,
            held=d.get("held") is True,
            skipped_version=str(d.get("skipped_version") or ""),
        )


_KINDS = {".efi": "EFI application", ".wim": "Windows image", ".img": "disk image",
          ".vhd": "virtual disk", ".vhdx": "virtual disk", ".vtoy": "virtual disk"}


@dataclass
class UnmanagedImage:
    """A bootable file on the drive that VEIM does not keep up to date."""
    path: str                       # from the drive root, "/"-separated
    size_bytes: int
    identity: Optional[IsoIdentity]  # None when not an official download
    excluded: bool                  # the user said to leave this one alone
    alias: str                      # its boot-menu name, "" if it has none
    # The old ISO of an update that could not be deleted yet; VEIM still will.
    to_delete: bool = False

    @property
    def filename(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def kind(self) -> str:
        return _KINDS.get(os.path.splitext(self.filename)[1].lower(), "ISO image")

    @property
    def ventoy_path(self) -> str:
        """The path Ventoy and ventoy.json know it by."""
        return f"/{self.path}"

    @property
    def in_managed(self) -> bool:
        """Directly in Managed_ISOs, where adopting leaves it."""
        return self.path.lower() == f"{MANAGED_DIRNAME}/{self.filename}".lower()


@dataclass
class _Deletion:
    """An old ISO still to be deleted, and what has to be true for that."""
    size: int           # still the file it was: one put there since is not VEIM's.
    mtime_ns: int       # Where a time reads differently elsewhere, it is kept.
    new: str            # the ISO that replaced it, which has to be there


@dataclass
class _Landing:
    """What an arrived download changes in the records, kept so that it can be
    made again to what the drive holds by the time it can be written."""
    ck: str
    item: InventoryItem
    replaces: str                       # the other file it takes over from, "" for none
    deletion: Optional[_Deletion]       # when that file is there, and VEIM's to delete


@dataclass
class Tidied:
    """What InventoryManager.tidy_managed did with one thing in Managed_ISOs."""
    name: str           # as it was found, relative to Managed_ISOs
    outcome: str        # "adopted", "moved", "stayed", or "deleted": replaced by an
                        # update earlier, which could not delete it then
    detail: str         # the name it was adopted as, where it went, why it stayed,
                        # or the ISO that replaced it
    reason: str = ""    # why it had to leave Managed_ISOs


def _is_link(path: str) -> bool:
    """A symlink, or an NTFS junction - which os.walk follows even with
    followlinks=False, and which os.path.islink does not call a link."""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)     # Python 3.12+
    if isjunction is not None:
        return isjunction(path)
    # Before 3.12: a junction is a reparse point, which only Windows reports.
    try:
        attributes = os.lstat(path).st_file_attributes
    except (OSError, AttributeError):
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _entry_is_link(entry: os.DirEntry) -> bool:
    """_is_link for an entry of a listing, which on Windows came with the
    answer: no further look at the drive."""
    if entry.is_symlink():
        return True
    if os.name != "nt":
        return False
    try:
        return entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def _gone(path: str) -> bool:
    """Whether there is certainly no such file. os.path.exists says no as well
    when a flaky stick cannot be read for a moment."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _same_file(a: str, b: str) -> bool:
    """Whether two names are one file: they are when only their case differs."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_plain_name(name: Any) -> bool:
    """A name of something directly in a folder, leading nowhere else."""
    return (isinstance(name, str) and name not in ("", os.curdir, os.pardir)
            and os.path.basename(name) == name)


def _is_drive_path(path: Any) -> bool:
    """A path as ventoy.json has them ("/Managed_ISOs/x.iso"), staying on the drive."""
    return (isinstance(path, str) and path.startswith("/")
            and all(_is_plain_name(part) for part in path[1:].split("/")))


def _same_bytes(old: InventoryItem, new: InventoryItem) -> bool:
    """Whether two records are proven to be of the very same image."""
    if old.digest and new.digest:
        return old.digest == new.digest
    return bool(old.sha256) and old.sha256 == new.sha256


def _human(size: int) -> str:
    return f"{size / 1024 ** 3:.2f} GB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.1f} MB"


@dataclass(frozen=True)
class _Volume:
    """What tells one drive from another that turns up at the same path."""
    device: int         # on Windows the volume's serial number
    size: int
    uuid: str           # Linux only, "" where it cannot be told
    is_mount: bool

    def is_still(self, now: Optional["_Volume"]) -> bool:
        """Whether `now`, found at the same path, is this volume."""
        if now is None or (self.is_mount and not now.is_mount):
            return False                # gone; perhaps with its mount point left behind
        if self.uuid and now.uuid:
            return self.uuid == now.uuid
        if self.device == now.device:
            return True
        # Plugged in again, a drive can get another device number on Linux and
        # macOS. The serial number Windows gives stays.
        return os.name != "nt" and self.size == now.size


def _volume_at(path: str) -> Optional[_Volume]:
    """The volume `path` is on now, or None when there is no such folder."""
    try:
        st = os.stat(path)
        if not stat.S_ISDIR(st.st_mode):
            return None
        is_mount = os.path.ismount(path)
        if os.name == "nt":
            return _Volume(st.st_dev, 0, "", is_mount)
        fs = os.statvfs(path)
        size = fs.f_frsize * fs.f_blocks
    except OSError:
        return None
    uuid = ""
    try:
        with os.scandir("/dev/disk/by-uuid") as entries:
            uuid = next((e.name for e in entries if e.stat().st_rdev == st.st_dev), "")
    except OSError:
        pass                    # macOS, or a system without udev
    return _Volume(st.st_dev, size, uuid, is_mount)


def _one_at_a_time(change: Callable) -> Callable:
    """A change to the records: a download records what it brought on its own
    thread, while the user may be changing something in the window."""
    @functools.wraps(change)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return change(self, *args, **kwargs)
    return wrapper


class _Records(dict):
    """A dict that can be gone through while another thread changes it: what is
    gone through is what it held at that moment."""

    def __iter__(self):
        return iter(list(super().keys()))

    def keys(self):
        return list(super().keys())

    def values(self):
        return list(super().values())

    def items(self):
        return list(super().items())


class InventoryManager:
    def __init__(self, ventoy_root: str):
        self.lock = threading.RLock()       # held during any change
        self.ventoy_root = ventoy_root
        self.managed_dir = os.path.join(ventoy_root, MANAGED_DIRNAME)
        self.inventory_file = os.path.join(self.managed_dir, INVENTORY_FILENAME)
        self._notes_file = os.path.join(self.managed_dir, NOTES_FILENAME)
        self.ventoy_config = VentoyConfig(ventoy_root)
        self.items: Dict[str, InventoryItem] = _Records()  # keyed by f"{key}::{flavor_id}"
        # Filenames the user has said to leave alone, so they are not offered
        # for adoption again.
        self.excluded: set = set()
        # The inventory is there but could not be read: nothing is known about
        # what VEIM manages, so nothing may be moved, adopted or written.
        self.unreadable = False
        # The definitions that last sorted the drive, when newer than ours.
        self.sorted_by = ""
        # Filenames whose record is kept although the file is missing: deleted
        # to make room for the download that is to replace them.
        self.awaiting: Set[str] = set()
        # The same as the drive remembers them, with distro and flavor. Outlives
        # the record: what was set for the old ISO goes to the next of its kind.
        self.made_room: Dict[str, Tuple[str, str]] = {}
        # Old ISOs an update replaced but could not delete.
        self.to_delete: Dict[str, _Deletion] = {}
        # Files whose settings could not follow them, as paths on the drive:
        # where they were, and where they are.
        self.moved: Dict[str, str] = {}
        # Downloads that arrived and could not be recorded on the drive yet.
        self._unwritten: List[_Landing] = []
        # The menu names on the drive may not be those of its records: what
        # wrote them last, here or before, may not have got through.
        self._names_due = True
        # What the last write to the drive could not do, "" when it worked.
        self.last_error = ""
        self._unsaved = False       # the last write of the inventory itself failed
        self._written: Optional[dict] = None    # what it was, None once it may differ
        # The last tidying left something that changed within SETTLE_SECONDS:
        # worth another look once that time is over.
        self.unsettled = False
        self._volume = _volume_at(ventoy_root)
        self.load()
        # VEIM up to 1.1.2 confined Ventoy to Managed_ISOs, which hid every other
        # image on the drive. Undo that at once, not at the next download.
        if self.ventoy_config.dropped_old_defaults:
            self._note(self.ventoy_config.save())

    def present(self) -> bool:
        """Whether the drive is there, and is the one that was opened.

        A folder at the right path is not enough: another stick can turn up
        under the same letter, and an unmounted drive leaves its mount point
        behind as an ordinary folder of the computer's own disk.
        """
        now = _volume_at(self.ventoy_root)
        if self._volume is None:
            self._volume = now          # not there on opening: this is the first look at it
        return self._volume is not None and self._volume.is_still(now)

    def strangers(self, known: FrozenSet[str], busy: FrozenSet[str]) -> FrozenSet[tuple]:
        """What tidy_managed() would have to look at: files that are neither
        `known` nor `busy`, and known ones that are gone. The same answer twice
        means that nothing has changed. For any thread: it goes by what it is
        given, in lower case, and by the drive."""
        found, there = set(), set()
        for folder in (self.managed_dir, self.ventoy_root):
            try:
                with os.scandir(folder) as listing:
                    entries = list(listing)
            except OSError:
                continue
            for entry in entries:
                name = entry.name.lower()
                if folder == self.managed_dir:
                    there.add(name)
                    if name in known or name in busy or name == INVENTORY_FILENAME.lower():
                        continue
                if name.endswith((".part", ".tmp")):
                    continue
                size = changed = 0
                with contextlib.suppress(OSError):
                    if entry.is_file():
                        st = entry.stat()
                        size, changed = st.st_size, st.st_mtime
                found.add((folder, name, size, changed))
        return frozenset(found) | {("gone", name) for name in known - there}

    def _composite_key(self, key: str, flavor_id: str) -> str:
        return f"{key}::{flavor_id}" if flavor_id else key

    def _free_key(self, key: str, flavor_id: str, filename: str,
                  taken: Optional[Dict[str, str]] = None) -> str:
        """The inventory key for a record, made unique when the pair is taken.

        Two ISOs of one distro and flavor can sit on a drive at once - an old
        release kept next to a new one. Disambiguate rather than overwrite.
        `taken` is the filename under each key in use, the records' by default.
        """
        if taken is None:
            taken = {ck: item.filename for ck, item in self.items.items()}
        plain = ck = self._composite_key(key, flavor_id)
        n = 1
        while taken.get(ck, filename).lower() != filename.lower():
            # Numbered from the second on: a key outlives the name it was made
            # from, so one made from an old name may belong to another ISO now.
            ck = f"{plain}::{os.path.splitext(filename)[0]}" + (f" ({n})" if n > 1 else "")
            n += 1
        return ck

    def spare_key(self, key: str, flavor_id: str) -> str:
        """A key for a download that joins the ISOs of its edition and takes
        the place of none. Its record is given a better one."""
        return self._free_key(key, flavor_id, "")

    def key_for_file(self, filename: str) -> str:
        """The key of the record of a file, or "". A record is known by its
        filename, ignoring case as the drive does: its key is made up on
        reading and can change with what else is on the drive."""
        return next((ck for ck, item in self.items.items()
                     if item.filename.lower() == filename.lower()), "") if filename else ""

    def may_overwrite(self, filename: str) -> bool:
        """Whether a file of this name in Managed_ISOs is VEIM's: managed, or
        replaced by an update and still to be deleted."""
        return bool(self.key_for_file(filename)) or filename.lower() in {
            name.lower() for name in self.to_delete}

    def _is_awaiting(self, filename: str) -> bool:
        return filename.lower() in {name.lower() for name in self.awaiting}

    @_one_at_a_time
    def load(self):
        """Read the inventory from the drive.

        Called again before every change: another window, or another computer
        the stick was in, may have written it since. What was read before
        stays in place when there is nothing to read it from - the drive is
        unplugged, or the file is damaged. Nothing is written then either.
        """
        if not self.present():
            return
        self._written = None
        excluded: set = set()
        to_delete: Dict[str, _Deletion] = {}
        moved: Dict[str, str] = {}
        made_room: Dict[str, Tuple[str, str]] = {}
        records: List[InventoryItem] = []
        sorted_by = ""
        lost = False
        try:
            try:
                # utf-8-sig: an editor may have saved it with a BOM.
                raw = json.loads(read_shared(self.inventory_file, "utf-8-sig"))
            except FileNotFoundError:
                raw = {}
            notes = {} if NOTED_KEY in raw else self._read_notes()
            raw = {**{k: v for k, v in notes.items() if k != "records"}, **raw}
            noted = {str(n.get("filename")).lower(): n for n in notes.get("records", ())}
            if isinstance(raw.get(EXCLUDED_KEY), list):
                excluded = {str(name) for name in raw[EXCLUDED_KEY]}

            def entries(key: str, length: int) -> List[list]:
                value = raw.get(key)
                return [e for e in value if isinstance(e, list) and len(e) == length] \
                    if isinstance(value, list) else []

            # Files are deleted and renamed by these: only plain names in
            # Managed_ISOs, and paths that stay on the drive.
            to_delete = {name: _Deletion(size, mtime_ns, new)
                         for name, size, mtime_ns, new in entries(TO_DELETE_KEY, 4)
                         if _is_plain_name(name) and _is_plain_name(new)}
            moved = {old: new for old, new in entries(MOVED_KEY, 2)
                     if _is_drive_path(old) and _is_drive_path(new)}
            moved_flavors = definitions.get().moved_flavors
            made_room = {name: (moved_flavors.get((key, flavor_id), key), flavor_id)
                         for name, key, flavor_id in entries(MADE_ROOM_KEY, 3)
                         if _is_plain_name(name) and isinstance(key, str)
                         and isinstance(flavor_id, str)
                         # Put back since: it has its settings itself.
                         and _gone(os.path.join(self.managed_dir, name))}
            # Before any record: whether one may be let go depends on it.
            self.sorted_by = sorted_by = str(raw.get(DEFINITIONS_KEY, ""))
            for k, val in raw.items():
                if k in (EXCLUDED_KEY, DEFINITIONS_KEY) or not isinstance(val, dict):
                    continue
                item = InventoryItem.from_dict(val)
                if item.filename.lower() in noted:
                    item = self._completed(item, noted[item.filename.lower()])
                item.key = moved_flavors.get((item.key, item.flavor_id), item.key)
                size: Optional[int] = None
                gone = False
                try:
                    size = os.stat(os.path.join(self.managed_dir, item.filename)).st_size
                except FileNotFoundError:
                    gone = True
                except OSError as e:        # a flaky stick; the file may well be there
                    log.warning(f"Could not look at {item.filename}: {e}")
                if gone and not self._is_awaiting(item.filename):
                    log.info(f"ISO {item.filename} no longer exists on disk, skipping.")
                    lost = True
                    continue
                if not self._still_trackable(item):
                    log.info(f"{item.filename} is not a download VEIM can keep current; "
                             "leaving it alone.")
                    continue
                if item.size_bytes == 0 and size:
                    item.size_bytes = size
                records.append(item)
        except Exception as e:
            self.unreadable = True
            log.error(f"Error loading inventory from {self.inventory_file}: {e}")
            return
        if (lost or not raw) and not self.present():
            return          # pulled out while it was being read: not an empty drive
        # A window that read the drive meanwhile dropped the record of a file
        # that is only gone until its replacement has arrived.
        found = {item.filename.lower() for item in records}
        records += [item for item in self.items.values()
                    if self._is_awaiting(item.filename) and item.filename.lower() not in found]

        # A record keeps the key it had: the rows on screen and the transfers
        # running for them go by it.
        kept: Dict[str, str] = {}
        for item in records:
            ck = self.key_for_file(item.filename)
            plain = self._composite_key(item.key, item.flavor_id)
            if ck == plain or ck.startswith(plain + "::"):
                kept[item.filename.lower()] = ck
        taken = {ck: name for name, ck in kept.items()}
        items: Dict[str, InventoryItem] = {}
        for item in records:
            ck = kept.get(item.filename.lower()) or self._free_key(
                item.key, item.flavor_id, item.filename, taken)
            taken[ck] = item.filename
            items[ck] = item
        for item in items.values():         # deleted here, and that not written
            if self._is_awaiting(item.filename):
                made_room.setdefault(item.filename, (item.key, item.flavor_id))
        self.items, self.excluded = _Records(items), excluded
        self.to_delete, self.moved, self.made_room = to_delete, moved, made_room
        self.unreadable, self.sorted_by = False, sorted_by
        # What the drive does not say because it could not be written: without
        # it, an ISO just downloaded would be one VEIM knows nothing about.
        self._unwritten = [landing for landing in self._unwritten if not _gone(
            os.path.join(self.managed_dir, landing.item.filename))]
        for landing in self._unwritten:
            self._apply(landing)
        log.info(f"Loaded {len(self.items)} installed items from inventory.")

    @staticmethod
    def _completed(item: InventoryItem, note: Dict[str, Any]) -> InventoryItem:
        """A record an older version has written, with what it dropped - as far
        as that is about the same release, and the same file of it."""
        before = InventoryItem.from_dict(note)
        if before.version != item.version:
            return item
        marks = USER_MARKS
        if (before.installed_at, before.size_bytes) == (item.installed_at, item.size_bytes):
            marks += FILE_MARKS
        return replace(item, **{name: getattr(before, name) for name in marks})

    def _read_notes(self) -> Dict[str, Any]:
        """The second copy, {} when there is none worth reading."""
        try:
            notes = json.loads(read_shared(self._notes_file, "utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(notes, dict) or not isinstance(notes.get("records", []), list):
            return {}
        notes["records"] = [n for n in notes.get("records", []) if isinstance(n, dict)]
        return notes

    def _notes(self, left_to_do: Dict[str, list]) -> Dict[str, Any]:
        """What the second copy has to hold, {} when there is no need for one."""
        records = [item.to_dict() for item in self.items.values()
                   if any(getattr(item, name) for name in
                          (*USER_MARKS, "verified_at", "damaged"))]
        return {"records": records, **left_to_do} if records or left_to_do else {}

    def _write_notes(self, notes: Dict[str, Any]) -> bool:
        """Bring the second copy up to date. Without `notes` there is no file.
        Whether that worked."""
        try:
            if not notes:
                if os.path.lexists(self._notes_file):
                    os.remove(self._notes_file)
            elif self._read_notes() != notes:
                write_whole(self._notes_file, notes)
        except OSError as e:
            log.warning(f"Could not write {self._notes_file}: {e}")
            return False
        return True

    @_one_at_a_time
    def set_aside(self) -> str:
        """Move an inventory that cannot be read out of the way and start a
        new one. Which images the user said to leave alone is lost with it.
        Returns "" or why that did not work."""
        self.last_error = ""
        self.load()             # whatever held the file may be done with it
        if not self.present():
            return self._note(NOT_CONNECTED)
        if not self.unreadable:
            return ""
        # Not left in Managed_ISOs, where the next tidying would take it for
        # something that does not belong.
        new = self._free_root_name("veim_inventory.damaged.json")
        try:
            os.rename(self.inventory_file, os.path.join(self.ventoy_root, new))
        except OSError as e:
            return self._note(f"Could not move {INVENTORY_FILENAME} away: {reason_of(e)}.")
        log.info(f"Moved the unreadable inventory to /{new}")
        self.unreadable = False
        # What this window still knows from before the damage is worth keeping.
        return self._save()

    @property
    def unrecorded(self) -> bool:
        """Whether the drive's inventory lacks something that is known here:
        a download that arrived, or the last change."""
        return bool(self._unwritten) or self._unsaved

    @property
    def behind(self) -> bool:
        """Whether the definitions in use are older than ones that have
        already sorted this drive. Until they catch up, nothing VEIM has taken
        in is let go: what they do not recognise may be what they predate."""
        ours = definitions.get().version
        return (definitions.VERSION_PATTERN.fullmatch(self.sorted_by) is not None
                and definitions.VERSION_PATTERN.fullmatch(ours) is not None
                and version_key(ours) < version_key(self.sorted_by))

    def _still_trackable(self, item: InventoryItem) -> bool:
        """Re-examine a record that was taken in from the drive, not downloaded.

        Older versions adopted every ISO they found and guessed what it was
        from a word in the name. An inventory written by one can hold a
        customised image filed as the official release - offered an update that
        would overwrite it - and rows for ISOs that nothing can update. A record
        VEIM downloaded itself carries its URL and is never doubted.

        Its version, though, is read again from the filename when a rule knows
        the name: a recipe that changes how it writes a version ("8.1" became
        "8.1 (20260219)") would otherwise offer every such row an "update" to
        the very file already on the drive.
        """
        if item.url:
            found = identify(item.filename)
            if found and (found.key, found.flavor_id) == (item.key, item.flavor_id):
                item.version = found.version
            return True
        found = identify(item.filename)
        if (found is None or found.key != item.key) and self.behind:
            return True             # as newer definitions knew it; left as it is
        if found is None or found.key != item.key:
            return False
        # The guess often had the right distro but a placeholder version
        # ("Latest", "Live"), which made every check report an update.
        item.flavor_id, item.version = found.flavor_id, found.version
        return True

    def _note(self, problem: str) -> str:
        """Add to what the change under way could not do; hands it back."""
        if problem and problem not in self.last_error:
            self.last_error = f"{self.last_error} {problem}".strip()
        return problem

    def _begin(self) -> str:
        """Before any change: read what the drive holds now, so the change is
        made to that and not to what was read an hour ago. "" when there is a
        drive and an inventory to change, else why not."""
        self.last_error = ""
        self.load()
        if not self._writable():
            return self._note(self._why_not())
        if self._unwritten:
            # Not in the way of the change when it fails again: deleting
            # something may be what makes the room for it.
            self._note(self._write())
            self._names_due = True
        return ""

    def _writable(self) -> bool:
        return not self.unreadable and self.present()

    def _why_not(self) -> str:
        return UNREADABLE if self.unreadable else NOT_CONNECTED

    @_one_at_a_time
    def save(self) -> str:
        """Write the records as they are held here, and their menu names.
        Returns "" or what could not be written, also kept as last_error."""
        self.last_error = ""
        self._save()
        return self.last_error

    def _save(self) -> str:
        """save() within a change: returns only what went wrong with the
        inventory itself. A ventoy.json that cannot be written goes to
        last_error alone: the change was made, the boot menu lags behind."""
        if self._writable() and not self._unwritten:
            self._note(self._carry_over())
        problem = self._note(self._write())
        self._names_due = True
        if self._writable():
            self._note(self._name_in_menu())
        return problem

    def _name_in_menu(self) -> str:
        """Give every record its menu name. "" or why that did not work."""
        problem = self.ventoy_config.sync_aliases([
            {**i.to_dict(), "erases": bool(c := caution_for(i.key, i.flavor_id)) and c.erases}
            for i in self.items.values()])
        self._names_due = bool(problem)
        return problem

    def _write(self) -> str:
        """Write the inventory file. "" or why that did not work."""
        self._unsaved = True
        if not self._writable():
            log.error(f"Not writing {self.inventory_file}: {self._why_not()}")
            return self._why_not()
        try:
            data: Dict[str, Any] = {k: item.to_dict() for k, item in self.items.items()}
            if self.excluded:
                data[EXCLUDED_KEY] = sorted(self.excluded)
            left_to_do = {key: entries for key, entries in (
                (TO_DELETE_KEY, [[name, d.size, d.mtime_ns, d.new]
                                 for name, d in self.to_delete.items()]),
                (MOVED_KEY, [[old, new] for old, new in self.moved.items()]),
                (MADE_ROOM_KEY, [[name, *edition] for name, edition in self.made_room.items()]),
            ) if entries}
            data.update(left_to_do)
            # Old notes go first and new ones come last: an inventory that does
            # not count them must never be beside notes that say otherwise, and
            # none may tell of a change that was not made.
            notes = self._notes(left_to_do)
            if notes or not self._write_notes({}):
                data[NOTED_KEY] = True
            ours = definitions.get().version
            if definitions.VERSION_PATTERN.fullmatch(ours) and not self.behind:
                data[DEFINITIONS_KEY] = ours
            elif self.sorted_by:
                data[DEFINITIONS_KEY] = self.sorted_by
            # Written a moment ago in the same change, and nothing new since.
            if notes or data != self._written:
                self._written = None
                write_whole(self.inventory_file, data)
                self._written = data
            if notes:
                self._write_notes(notes)
            log.debug(f"Saved {len(self.items)} items to {self.inventory_file}")
        except Exception as e:
            log.error(f"Failed to save inventory: {e}")
            return f"Could not write {INVENTORY_FILENAME}: {reason_of(e)}."
        self._unsaved = False
        self._unwritten = []
        return ""

    # -- adoption ----------------------------------------------------------

    @staticmethod
    def _walk_images(folder: str, max_level: Optional[int] = None,
                     skip_trash: bool = True, skip_dot_underscore: bool = False) -> List[str]:
        """Bootable files under `folder` as Ventoy finds them, as "/"-separated paths."""
        return [path for path, _ in InventoryManager._list_bootable(
            folder, max_level, skip_trash, skip_dot_underscore)]

    @staticmethod
    def _list_bootable(folder: str, max_level: Optional[int], skip_trash: bool,
                       skip_dot_underscore: bool,
                       stopped: Optional[Callable[[], bool]] = None) -> List[Tuple[str, int]]:
        """Bootable files under `folder` as Ventoy finds them, with their sizes.

        Ventoy skips a folder below `folder` that holds a .ventoyignore,
        together with everything below it; trash folders; its own plugin
        helpers; and anything more than VTOY_MAX_SEARCH_LEVEL folders deep -
        0 being `folder`'s own files.

        One listing per folder says what each entry is, so nothing on a slow
        stick is asked about twice. `stopped` is asked before each folder, and
        ends the walk with what it has.
        """
        found = []
        todo: List[Tuple[str, List[str]]] = [(folder, [])]
        while todo and not (stopped and stopped()):
            path, parts = todo.pop()
            try:
                with os.scandir(path) as listing:
                    entries = list(listing)
            except OSError:
                continue                # gone, or not ours to read
            if parts and any(e.name.startswith(IGNORE_MARKER) and not e.is_dir()
                             for e in entries):
                continue
            for entry in entries:
                try:
                    if entry.is_dir():
                        # A link or an NTFS junction leads off the drive, or
                        # round in a circle.
                        if ((max_level is None or len(parts) < max_level)
                                and not (skip_trash and _is_trash(entry.name))
                                and not _entry_is_link(entry)):
                            todo.append((entry.path, parts + [entry.name]))
                    elif (is_bootable(entry.name) and entry.name not in VENTOY_HELPERS
                          and not (skip_dot_underscore and entry.name.startswith("._"))):
                        found.append(("/".join(parts + [entry.name]), entry.stat().st_size))
                except OSError:
                    continue            # gone since the listing
        return sorted(found, key=lambda f: f[0].lower())

    def _tracked_paths(self) -> set:
        """Tracked files as drive paths, lower-cased: FAT, exFAT and NTFS ignore
        case, so a tracked ISO renamed only in case is still the tracked file."""
        return {f"{MANAGED_DIRNAME}/{item.filename}".lower() for item in self.items.values()}

    def _is_tracked(self, image: UnmanagedImage) -> bool:
        """Whether VEIM tracks `image` by now - a download can land on its name
        while a dialog about it is open."""
        return image.path.lower() in self._tracked_paths()

    @staticmethod
    def _search_base(drive_root: str, config: VentoyConfig) -> str:
        """Where Ventoy starts looking: the drive root, unless the user's own
        ventoy.json names a folder on it."""
        root = config.search_root().strip("/")
        base = os.path.abspath(os.path.join(drive_root, *root.split("/")))
        drive = os.path.abspath(drive_root)
        # A "/../elsewhere" is no folder on the drive; Ventoy finds nothing
        # there, and nothing off the drive is VEIM's to list or delete.
        try:
            inside = os.path.commonpath([base, drive]) == drive
        except ValueError:
            inside = False              # "/D:/x" is another drive to Windows
        return base if inside else drive_root

    def menu_root(self) -> str:
        """The folder Ventoy starts looking in: the drive root, unless the
        user's own ventoy.json names another that is there."""
        base = self._search_base(self.ventoy_root, self.ventoy_config)
        return base if os.path.isdir(base) else self.ventoy_root

    def managed_in_menu(self) -> bool:
        """Whether Ventoy lists the top of Managed_ISOs, given the user's own
        search root and depth. VEIM sets neither, so normally it does."""
        return not self.ventoy_config.folder_problem(f"/{MANAGED_DIRNAME}")

    def menu_problem(self, ventoy_path: str) -> str:
        """Why Ventoy will not list the image at `ventoy_path`, "" when it
        will. Goes by ventoy.json as it was last read, so asking it for every
        row costs nothing."""
        return self.ventoy_config.menu_problem(ventoy_path)

    def unlisted(self, ventoy_path: str) -> bool:
        """Whether the image is missing from the user's own image_list, which
        is what show_in_menu() can do something about."""
        return self.ventoy_config.unlisted(ventoy_path)

    @_one_at_a_time
    def show_in_menu(self, *ventoy_paths: str) -> str:
        """Add images to the image_list the user keeps in ventoy.json.
        Returns "" once Ventoy lists them, else why it still does not."""
        self.last_error = ""
        if not self.present():
            return self._note(NOT_CONNECTED)
        return self._note(self.ventoy_config.show(*ventoy_paths))

    def settings_for(self, ventoy_path: str) -> List[str]:
        """What the user's ventoy.json sets for this image, in words
        ("persistence", "password"). Deleting the image leaves it there."""
        if self.present():
            self.ventoy_config.load()
        return self.ventoy_config.plugins_naming(ventoy_path)

    def unmanaged_images(self) -> List[UnmanagedImage]:
        """Every bootable file on the drive that VEIM does not track.

        That is everything Ventoy lists: the whole drive, as deep as
        ventoy.json lets it look. VEIM tracks only the top of Managed_ISOs, so
        a file anywhere else is unmanaged even when it shares a tracked file's
        name.
        """
        self.ventoy_config.load()
        return self.image_scan()()

    def image_scan(self, stopped: Optional[Callable[[], bool]] = None
                   ) -> Callable[[], List[UnmanagedImage]]:
        """unmanaged_images() as a function that can run on another thread:
        the walk takes seconds on a full stick. It works from a copy of what
        is known now and touches nothing of the manager's. Once `stopped()`
        is true it ends early, and what it returns is not the whole drive."""
        root = self.ventoy_root
        tracked, excluded = self._tracked_paths(), set(self.excluded)
        to_delete = {f"{MANAGED_DIRNAME}/{name}".lower() for name in self.to_delete}

        def scan() -> List[UnmanagedImage]:
            config = VentoyConfig(root)
            base = InventoryManager._search_base(root, config)
            prefix = os.path.relpath(base, root)
            prefix = "" if prefix == os.curdir else prefix.replace(os.sep, "/") + "/"
            images = []
            for rel, size in InventoryManager._list_bootable(
                    base, config.max_search_level(), config.filters_trash(),
                    config.filters_dot_underscore(), stopped):
                path = prefix + rel
                if path.lower() in tracked:
                    continue
                name = path.rsplit("/", 1)[-1]
                images.append(UnmanagedImage(
                    path=path, size_bytes=size, identity=identify(name),
                    excluded=name in excluded, alias=config.alias_for(f"/{path}"),
                    to_delete=path.lower() in to_delete))
            return images

        return scan

    def find_candidates(self, include_excluded: bool = False) -> List[UnmanagedImage]:
        """Unmanaged images named exactly like a download the catalog offers.

        Nothing is taken in from here on its own account: a candidate is only
        ever adopted because the user picked it. An image that identify() does
        not recognise is not a candidate at all - see the definitions' iso_identity.
        """
        return [i for i in self.unmanaged_images()
                if i.identity is not None and not i.to_delete
                and (include_excluded or not i.excluded)]

    def _at(self, drive_path: str) -> str:
        """Where a path as ventoy.json has it is on this computer."""
        return os.path.join(self.ventoy_root, *drive_path.strip("/").split("/"))

    def _full_path(self, image: UnmanagedImage) -> str:
        return self._at(image.path)

    def _move(self, image: UnmanagedImage, moved: UnmanagedImage) -> str:
        """Move an image to where `moved` says, menu name and all.

        Returns "" on success, else what went wrong. Never overwrites: the
        drive is FAT or exFAT, where a name differing only in case is the same
        file, and os.path.exists answers the same way. It all happens on the
        one drive, so this is a rename - and os.rename, unlike os.replace,
        refuses to overwrite on Windows should another file appear meanwhile.
        """
        if self._is_tracked(image):
            return f"{image.filename} is managed by VEIM now; it was left where it is."
        dst = self._full_path(moved)
        where = moved.ventoy_path.rsplit("/", 1)[0] or "the drive root"
        if os.path.exists(dst):
            return f"{where} already holds a file named {image.filename}."
        try:
            if not os.path.isdir(os.path.dirname(dst)):
                os.mkdir(os.path.dirname(dst))
            self._rename(image.ventoy_path, moved.ventoy_path)
        except OSError as e:
            log.error(f"Could not move {image.ventoy_path} to {where}: {e}")
            return f"Could not move {image.filename}: {reason_of(e)}"
        return ""

    def _rename(self, old: str, new: str):
        """Move a file or folder on the drive, and let what is set for it
        follow. Written down first where there is something to follow: should
        the stick be pulled out in between, the next start sees to it. Raises
        OSError when it cannot be moved."""
        if self._has_settings(old):
            self.moved[old] = new
            self._write()
        try:
            os.rename(self._at(old), self._at(new))
        except OSError:
            if self.moved.pop(old, None):
                self._write()
            raise
        log.info(f"Moved {old} to {new}")
        self._has_moved(old, new)

    def _has_settings(self, path: str) -> bool:
        """Whether something goes by where this file or folder is."""
        return (self.ventoy_config.mentions(path)
                or any(os.path.isfile(self._at(path) + s) for s in COMPANION_SUFFIXES))

    def _has_moved(self, old: str, new: str):
        """Let what is set for a file or folder follow it from `old` to `new`,
        now or, when that does not work, later."""
        before = dict(self.moved)
        self._retarget(old, new)
        self.moved[old] = new
        if not self._note(self._follow(old, new, COMPANION_SUFFIXES)):
            del self.moved[old]
        if self.moved != before:
            self._note(self._write())

    def _retarget(self, old: str, new: str):
        """What was to follow to `old` now has to go on to `new`."""
        self.moved = {a: new if b == old else b for a, b in self.moved.items()
                      if not (a == new and b == old)}

    def _follow(self, old: str, new: str, suffixes: Tuple[str, ...],
                keep_existing: bool = False, reread: bool = True) -> str:
        """Hand over what ventoy.json says about `old`, and the files Ventoy
        pairs with an image - never over one that is there already. Can be
        repeated until it works. "" or what could not be done."""
        problems = []
        old_file, new_file = self._at(old), self._at(new)
        for suffix in suffixes:
            beside = old_file + suffix
            if suffix == VCFG and not os.path.isfile(beside):
                # With its image deleted to make room, VEIM up to 1.3 takes it
                # for something that does not belong in Managed_ISOs.
                stray = os.path.join(self.ventoy_root, os.path.basename(old_file))
                if not os.path.lexists(stray):
                    beside = stray + suffix
            if os.path.isfile(beside) and not os.path.lexists(new_file + suffix):
                try:
                    os.rename(beside, new_file + suffix)
                except OSError as e:
                    log.error(f"Could not move {beside} along with its image: {e}")
                    problems.append(f"Could not move {os.path.basename(old_file)}{suffix} along "
                                    f"with its image: {reason_of(e)}.")
        # An entry can name the .vcfg too. Only once it is at the new place.
        went = (VCFG,) if _gone(old_file + VCFG) and os.path.isfile(new_file + VCFG) else ()
        problems.append(self.ventoy_config.move_alias(old, new, keep_existing, went, reread))
        return " ".join(p for p in problems if p)

    def _carry_over(self) -> str:
        """Let settings that could not follow their file do so now. Returns
        what still does not work; self.moved holds what is left to do."""
        problems = []
        replaced = {f"/{MANAGED_DIRNAME}/{name}" for name in self.to_delete}
        if self.moved:
            self.ventoy_config.load()       # once for all of them
        # The newest first: what was set for the ISO before last comes after
        # what was set for the last one.
        for old, new in reversed(list(self.moved.items())):
            old_file, new_file = self._at(old), self._at(new)
            name = new.rsplit("/", 1)[1]
            own_again = (os.path.lexists(old_file) and old not in replaced
                         and not _same_file(old_file, new_file))
            if own_again or (_gone(new_file) and name not in self.made_room):
                del self.moved[old]         # it is not the old file's successor any more
                continue
            problem = self._follow(old, new, (VCFG,), keep_existing=True, reread=False)
            if problem:
                problems.append(problem)
            else:
                del self.moved[old]
        # A ventoy.json that cannot be read is the same problem for each.
        return " ".join(dict.fromkeys(problems))

    @staticmethod
    def _remove_checksums(path: str):
        """Drop the checksum files beside an image whose bytes are gone: they
        would only tell Ventoy that the new ones are wrong."""
        for suffix in CHECKSUM_SUFFIXES:
            if os.path.isfile(path + suffix):
                try:
                    os.remove(path + suffix)
                except OSError as e:
                    log.error(f"Could not delete {path + suffix}: {e}")

    @_one_at_a_time
    def delete_image(self, image: UnmanagedImage) -> str:
        """Delete an unmanaged image and its boot-menu name. "" on success."""
        error = self._begin()
        if error:
            return error
        if self._is_tracked(image):
            return f"{image.filename} is managed by VEIM now; it was not deleted."
        path = self._full_path(image)
        try:
            os.remove(path)
        except OSError as e:
            log.error(f"Failed to delete {path}: {e}")
            return f"Could not delete {image.filename}: {reason_of(e)}"
        log.info(f"Deleted {path}")
        self._note(self.ventoy_config.set_alias(image.ventoy_path, ""))
        return ""

    @_one_at_a_time
    def set_image_alias(self, image: UnmanagedImage, alias: str) -> str:
        """Name an unmanaged image in the boot menu; "" goes back to its
        filename. Returns "" or why the name could not be written."""
        self.last_error = ""
        if not self.present():
            return self._note(NOT_CONNECTED)
        return self._note(self.ventoy_config.set_alias(image.ventoy_path, alias.strip()))

    @_one_at_a_time
    def adopt(self, image: UnmanagedImage, display_name: str) -> str:
        """Start tracking an unmanaged image the catalog recognises.

        VEIM tracks and updates only the top of Managed_ISOs, so an image
        anywhere else is moved there first - never over another file. Its
        menu name becomes the automatic one. Returns "" on success, else what
        went wrong.
        """
        error = self._begin()
        if error:
            return error
        self.ventoy_config.load()
        return self._adopt(image, display_name)

    @_one_at_a_time
    def adopt_many(self, images: List[Tuple[UnmanagedImage, str]],
                   excluded: Dict[str, bool]) -> List[str]:
        """adopt() for several, and set_excluded() for filenames, written once.
        Returns for each image, and after them for each filename, "" or what
        went wrong."""
        error = self._begin()
        if error:
            return [error] * (len(images) + len(excluded))
        self.ventoy_config.load()
        known = set(self.items)
        errors = [self._adopt(image, name, write=False) for image, name in images]
        # After the adoptions: being left alone goes by filename, and adopting
        # a file of the same name would clear the answer.
        before = set(self.excluded), self.to_delete
        for filename, leave in excluded.items():
            self._leave_alone(filename, leave)
        error = self._save() if excluded or not all(errors) else ""
        if error:
            for ck in set(self.items) - known:
                del self.items[ck]
            self.excluded, self.to_delete = before
        return [e or error for e in errors] + [error] * len(excluded)

    def _adopt(self, image: UnmanagedImage, display_name: str, write: bool = True) -> str:
        """adopt() on an inventory and a ventoy.json that have just been read.
        Without `write` it is for the caller to save()."""
        if image.identity is None:
            return f"{image.filename} is not an image VEIM can update."
        if not image.in_managed and not self.managed_in_menu():
            return (f"Ventoy's own settings keep it from looking in {MANAGED_DIRNAME}, "
                    f"where VEIM would move {image.filename}: it would drop out of "
                    "the boot menu. It was left where it is.")
        if self._is_tracked(image):
            return f"{image.filename} is managed by VEIM already."
        if not image.in_managed:
            error = self._move(image, replace(image, path=f"{MANAGED_DIRNAME}/{image.filename}"))
            if error:
                return error
            image = replace(image, path=f"{MANAGED_DIRNAME}/{image.filename}")
        path = self._full_path(image)
        if not os.path.exists(path):
            return f"{image.filename} is no longer on the drive."
        # The file's own name on the drive, which a record must match exactly.
        filename = os.path.basename(path)
        found = image.identity
        ck = self._free_key(found.key, found.flavor_id, filename)
        self.items[ck] = InventoryItem(
            key=found.key, flavor_id=found.flavor_id, display_name=display_name,
            version=found.version, filename=filename, size_bytes=os.path.getsize(path))
        self.excluded.discard(filename)
        self._forget_deletion(filename)
        # Copied in by hand, it is still what a download was to bring.
        self._inherit(found.key, found.flavor_id, filename)
        error = self._save() if write else ""
        if error:
            # Nothing on the drive says it is managed, so neither does VEIM.
            del self.items[ck]
        return error

    def _forget_deletion(self, filename: str):
        """The file of this name is wanted again: no longer one to delete."""
        self.to_delete = {name: d for name, d in self.to_delete.items()
                          if name.lower() != filename.lower()}

    def _keep_replaced_by(self, filename: str):
        """This ISO is no longer VEIM's: what it had replaced may be the only
        one of its kind the user has left, and stays."""
        self.to_delete = {name: d for name, d in self.to_delete.items()
                          if d.new.lower() != filename.lower()}

    @_one_at_a_time
    def release(self, ck: str, exclude: bool) -> str:
        """Stop tracking an ISO, and move it out to the drive root, where it
        still boots: Managed_ISOs holds only what VEIM manages.

        Returns where it went ("/name.iso"), or "" if it could not be moved -
        it is released all the same, and the next tidy_managed() tries again.
        Should the drive or its inventory not be there to change, it is still
        managed, and last_error says why.
        """
        filename = self.items[ck].filename if ck in self.items else ""
        if self._begin():
            return ""
        ck = self.key_for_file(filename)
        if not ck:
            return ""
        item = self.items.pop(ck)
        self.awaiting.discard(item.filename)
        self.made_room.pop(item.filename, None)
        self._keep_replaced_by(item.filename)
        news = exclude and item.filename not in self.excluded
        if news:
            self.excluded.add(item.filename)
        if self._save():
            self.items[ck] = item
            if news:
                self.excluded.discard(item.filename)
            return ""
        # The name VEIM gave it is VEIM's; once it is not managed, its file
        # name is what the menu shows, and the user may choose another.
        self._note(self.ventoy_config.set_alias(f"/{MANAGED_DIRNAME}/{item.filename}", ""))
        new, error = self._evict(item.filename)
        if error:
            log.error(f"Could not move {item.filename} out of {MANAGED_DIRNAME}: {error}")
            return ""
        if news and new != item.filename:
            # The root had a file of that name already, and that one is still
            # to be asked about. This one's new name is never offered.
            self.excluded.discard(item.filename)
            self._save()
        return f"/{new}"

    # -- keeping Managed_ISOs to what VEIM manages ---------------------------

    def _free_root_name(self, name: str) -> str:
        """`name`, or "name (2).iso" and so on if the drive root has one already."""
        stem, ext = os.path.splitext(name)
        candidate, n = name, 2
        while os.path.lexists(os.path.join(self.ventoy_root, candidate)):
            candidate, n = f"{stem} ({n}){ext}", n + 1
        return candidate

    def _evict(self, name: str) -> Tuple[str, str]:
        """Move Managed_ISOs/<name>, a file or a folder, to the drive root -
        under a free name, never over anything - and its menu names with it.
        Returns (the name it has now, "") or ("", what went wrong)."""
        new = self._free_root_name(name)
        try:
            self._rename(f"/{MANAGED_DIRNAME}/{name}", f"/{new}")
        except OSError as e:
            return "", reason_of(e)
        return new, ""

    @_one_at_a_time
    def tidy_managed(self, name_for: Callable[[UnmanagedImage], Optional[str]],
                     busy: Set[str] = frozenset(),
                     busy_editions: Set[Tuple[str, str]] = frozenset(),
                     now: Optional[float] = None) -> List["Tidied"]:
        """Leave in Managed_ISOs only what VEIM manages.

        Every image VEIM can recognise and update is adopted where it lies -
        one in a subfolder moved to the top first. Everything else - an image
        it does not recognise, one the user said to leave alone, any other
        file, any folder - goes to the drive root, where Ventoy boots it just
        the same. Drives set up by earlier versions, which kept everything in
        Managed_ISOs, are sorted out this way; so is whatever the user drops
        in there later.

        `name_for` gives the name to adopt an image under, or None when the
        catalog cannot update it. Left where they are, for a later pass: the
        filenames in `busy`, which a download is writing or has just written;
        images of an edition in `busy_editions`, which a download of that
        edition would take for the release it replaces; and anything that may
        still be arriving. Returns what was done.
        """
        # What another window has written by now - not what was read when this
        # one opened. With the drive unplugged nothing on it can be sorted.
        # Nor while a download that arrived could not be recorded.
        self.unsettled = False
        if self._begin() or self._unwritten or not os.path.isdir(self.managed_dir):
            return []
        self.ventoy_config.load()
        now = time.time() if now is None else now
        busy = {b.lower() for b in busy}
        reasons: Dict[str, str] = {}

        # First, so that an old ISO an update replaced is not adopted again.
        done = self._finish_updates(busy)
        busy |= {name.lower() for name in self.to_delete}
        if self._names_due:
            self._name_in_menu()        # said when it first failed
        self._drop_part_records(busy, now)

        def recent(st: os.stat_result) -> bool:
            age = now - st.st_mtime
            # Dated in the future, it is as recent as ever a minute from now.
            self.unsettled |= -SETTLE_SECONDS < age < SETTLE_SECONDS
            return age < SETTLE_SECONDS

        def arriving(path: str) -> bool:
            """Being written still: by a browser (a sibling .part and the
            like), or by a copy that started less than a minute ago."""
            if any(os.path.lexists(path + suffix) for suffix in IN_FLIGHT_SUFFIXES):
                return True
            try:
                st = os.stat(path)
            except OSError:
                return True
            return (stat.S_ISREG(st.st_mode) and st.st_size == 0) or recent(st)

        def left_alone(name: str) -> bool:
            low = name.lower()
            return (low in busy or low.endswith(IN_FLIGHT_SUFFIXES)
                    or low in OS_LITTER or low.startswith("._"))

        tracked = {item.filename.lower() for item in self.items.values()}
        known, taken_in = set(self.items), []       # recorded together, below
        found = []
        for dirpath, dirnames, filenames in os.walk(self.managed_dir):
            dirnames[:] = [d for d in dirnames if not _is_link(os.path.join(dirpath, d))]
            rel = os.path.relpath(dirpath, self.managed_dir)
            if rel == os.curdir:
                found += filenames
                continue
            parts = rel.split(os.sep)
            found += ["/".join(parts + [f]) for f in filenames]
            # One large file on its way into a folder does not touch the
            # folder's own time. Only the times count here: a partial file
            # abandoned long ago must not keep the folder for ever.
            for f in filenames:
                try:
                    if recent(os.stat(os.path.join(dirpath, f))):
                        busy.add(parts[0].lower())
                        break
                except OSError:
                    continue
        for rel in sorted(found, key=str.lower):
            name = rel.rsplit("/", 1)[-1]
            full = os.path.join(self.managed_dir, *rel.split("/"))
            if (not is_bootable(name) or left_alone(name)
                    or ("/" not in rel and name.lower() in tracked)
                    or ("/" in rel and rel.split("/", 1)[0].lower() in busy)
                    or arriving(full)):
                continue
            identity = identify(name)
            if identity and (identity.key, identity.flavor_id) in busy_editions:
                busy.add(rel.split("/", 1)[0].lower())      # until that download is done
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                continue                    # gone since the listing
            image = UnmanagedImage(path=f"{MANAGED_DIRNAME}/{rel}", size_bytes=size,
                                   identity=identity, excluded=name in self.excluded, alias="")
            if image.identity is None:
                reasons[rel] = "not recognised as an official download from the catalog"
                continue
            if image.excluded:
                reasons[rel] = "you chose to leave it alone"
                continue
            display_name = name_for(image)
            if display_name is None:
                reasons[rel] = "the catalog no longer offers that edition"
                continue
            # One that has to be moved first is on record as soon as it was.
            error = self._adopt(image, display_name, write="/" in rel)
            if error:
                if self._unsaved:
                    return done             # no telling what is managed: move nothing
                reasons[rel] = error
            else:
                (done if "/" in rel else taken_in).append(Tidied(rel, "adopted", display_name))
                tracked.add(name.lower())
        if taken_in:
            names = {t.name.lower() for t in taken_in}
            if self._save():
                for ck, item in self.items.items():
                    if ck not in known and item.filename.lower() in names:
                        del self.items[ck]
                return done
            done += taken_in

        if self.behind:
            log.info(f"Definitions {definitions.get().version} are older than the "
                     f"{self.sorted_by} that last sorted this drive: moving nothing out "
                     "of Managed_ISOs")
            return done
        tracked = {item.filename.lower() for item in self.items.values()}
        try:
            entries = sorted(os.listdir(self.managed_dir), key=str.lower)
        except OSError as e:
            log.error(f"Could not list {self.managed_dir}: {e}")
            return done
        for entry in entries:
            low = entry.lower()
            full = os.path.join(self.managed_dir, entry)
            if low == INVENTORY_FILENAME or low in tracked or left_alone(entry):
                continue
            if not os.path.lexists(full):
                continue                    # an image's .vcfg, moved along with it
            image = next((entry[:-len(s)] for s in COMPANION_SUFFIXES if low.endswith(s)), "")
            if image and (image.lower() in tracked or left_alone(image)
                          or self._has_heir(image)
                          or os.path.lexists(os.path.join(self.managed_dir, image))):
                continue                    # stays as long as its image does
            if arriving(full):
                continue
            is_folder = os.path.isdir(full)
            if is_folder:
                reason = "a folder of your own, and Managed_ISOs holds only what VEIM manages"
                inside = [f"{k.split('/', 1)[1]}: {r}" for k, r in reasons.items()
                          if k.lower().startswith(low + "/")]
                if inside:
                    reason += " (inside, not adopted - " + "; ".join(inside) + ")"
            elif entry in reasons:
                reason = reasons[entry]
            elif is_bootable(entry):
                reason = "not managed by VEIM"
            else:
                reason = "not a bootable image"
            new, error = self._evict(entry)
            if error:
                done.append(Tidied(entry, "stayed", error, reason))
            else:
                done.append(Tidied(entry, "moved", f"/{new}", reason))
        return done

    def _has_heir(self, name: str) -> bool:
        """Whether what lies beside an image that is gone is still to go to
        the one that takes its place."""
        low = name.lower()
        return (low in {n.lower() for n in self.made_room}
                or f"/{MANAGED_DIRNAME}/{low}".lower() in {old.lower() for old in self.moved})

    def _finish_updates(self, busy: Set[str]) -> List[Tidied]:
        """Do what earlier updates could not: hand over settings, and delete
        the old ISOs that were in use when the new ones landed."""
        done = []
        before = dict(self.to_delete), dict(self.moved)
        if self.moved:
            # Said when it first failed; not again with every look at the window.
            problem = self._carry_over()
            if problem:
                log.info(f"Settings still to be handed over: {problem}")
        for name, deletion in before[0].items():
            if name.lower() in busy or deletion.new in self.made_room:
                continue        # being written again, or its replacement is being replaced
            try:
                if self._delete_replaced(name):
                    done.append(Tidied(name, "deleted", deletion.new))
            except OSError as e:
                log.info(f"Still cannot delete {name}: {e}")
        if (self.to_delete, self.moved) != before:
            self._save()
        return done

    def _drop_part_records(self, busy: Set[str], now: float):
        """Delete what is recorded about partial files that are gone: an older
        VEIM finishes a download and leaves the record, of which it knows
        nothing."""
        for name in os.listdir(self.managed_dir):
            stem = name[:-len(PART_RECORD)]
            path = os.path.join(self.managed_dir, name)
            if (not name.lower().endswith(PART_RECORD) or stem.lower() in busy
                    or os.path.lexists(os.path.join(self.managed_dir, stem + ".part"))):
                continue
            try:
                if now - os.stat(path).st_mtime >= SETTLE_SECONDS:
                    os.remove(path)
                    log.info(f"Deleted {name}: there is no partial file to it")
            except OSError as e:
                log.warning(f"Could not delete {name}: {e}")

    def _delete_replaced(self, name: str) -> bool:
        """Delete an old ISO that an update has replaced. False when it is not
        to be deleted after all; raises OSError when it cannot be now: Windows
        does not delete one that is mounted or open in a virtual machine."""
        deletion = self.to_delete[name]
        path = os.path.join(self.managed_dir, name)
        delete = (not self.key_for_file(name) and self.key_for_file(deletion.new) != ""
                  and name.lower() not in {n.lower() for n in self.excluded})
        try:
            os.stat(os.path.join(self.managed_dir, deletion.new))
            now = os.stat(path)
            delete &= (now.st_size, now.st_mtime_ns) == (deletion.size, deletion.mtime_ns)
        except FileNotFoundError:
            delete = False          # the only one left, or gone already
        if delete:
            os.remove(path)
            log.info(f"Deleted {path}, which an update had replaced")
            self._remove_checksums(path)
        del self.to_delete[name]
        return delete

    @_one_at_a_time
    def set_excluded(self, filename: str, excluded: bool) -> str:
        """Remember that an ISO is to be left alone, or stop remembering it.
        Returns "" or why that could not be written."""
        error = self._begin()
        if error:
            return error
        before = set(self.excluded), self.to_delete
        self._leave_alone(filename, excluded)
        error = self._save()
        if error:
            self.excluded, self.to_delete = before
        return error

    def _leave_alone(self, filename: str, leave: bool):
        if leave:
            self.excluded.add(filename)
            self._forget_deletion(filename)
        else:
            self.excluded.discard(filename)

    # -- records -----------------------------------------------------------

    def get_all_items(self) -> List[InventoryItem]:
        return list(self.items.values())

    def get_item(self, key: str, flavor_id: str = "") -> Optional[InventoryItem]:
        ck = self._composite_key(key, flavor_id)
        return self.items.get(ck)

    def _purge_other_entries_for_file(self, filename: str, keep_ck: str):
        """Drop stale entries that point at `filename` under a different key.

        A download can land on a file that is already tracked - the second of
        two ISOs of one distro updating to the release the first already has.
        Without this, one ISO occupies two inventory slots and the dashboard
        draws two cards for it.
        """
        if not filename:
            return
        duplicates = [
            ck for ck, item in self.items.items()
            if ck != keep_ck and item.filename.lower() == filename.lower()
        ]
        for ck in duplicates:
            log.info(f"Merged duplicate inventory entry {ck} for {filename}")
            del self.items[ck]

    @_one_at_a_time
    def add_or_update(self, key: str, flavor_id: str, display_name: str, version: str,
                      filename: str, size_bytes: int = 0, sha256: str = "", url: str = "",
                      ck: str = "", digest: str = "", replaces: Optional[str] = None) -> str:
        """Record an ISO, replacing the record - and the file - it supersedes.

        `replaces` is the filename this download set out to replace, "" for
        none. Only that file is ever deleted: a record that has turned up under
        the same key meanwhile - an older release adopted while the new one was
        downloading - is somebody's to keep, and the new ISO gets a key of its
        own. None means the file on record under `ck`.

        `ck` names the record to replace when that is not the distro-and-flavor
        one: a second ISO of the same pair is filed under a longer key (see
        _free_key), and updating it must not overwrite the first.

        What ventoy.json and a .vcfg set for the old file goes over to the new
        one. An ISO that make_room() deleted for this edition counts as the old
        file when no other is named. While the inventory cannot be read, the
        ISO is known here alone, and recorded with the first change after that.
        Returns "" or what could not be done, in sentences.
        """
        ck = ck or self._composite_key(key, flavor_id)
        if replaces is None:
            replaces = self.items[ck].filename if ck in self.items else ""
        old_item = self.items.get(self.key_for_file(replaces))
        refilled = filename in self.made_room       # not after reading: the file is back
        if self._begin() and not self.present():
            return self.last_error
        replaces = replaces or next(iter(self._made_room_for(key, flavor_id)), "")

        new_path = os.path.join(self.managed_dir, filename)
        old_path = os.path.join(self.managed_dir, replaces)
        if replaces and not os.path.exists(new_path) and os.path.exists(old_path):
            return self._note(f"The new {filename} is not on the drive, so {replaces} was kept.")

        old_ck = self.key_for_file(replaces)
        old_item = self.items.get(old_ck, old_item)
        item = InventoryItem(
            key=key,
            flavor_id=flavor_id,
            display_name=display_name,
            version=version,
            filename=filename,
            size_bytes=size_bytes,
            sha256=sha256,
            url=url,
            digest=digest,
            digest_is_own=bool(digest) and not url,     # copied from this computer
        )
        same = bool(replaces) and (replaces == filename or (
            replaces.lower() == filename.lower() and _same_file(old_path, new_path)))
        # The record of the file this download was written over, if it was one.
        before = self.items.get(self.key_for_file(filename)) or (old_item if same else None)
        for old in (old_item, before):
            if old is not None and old.version == version:
                # The same release again. What was said about it still stands.
                item.held, item.skipped_version = old.held, old.skipped_version
        if (before is None and refilled) or (before is not None and not _same_bytes(before, item)):
            self._remove_checksums(new_path)

        landing = _Landing(old_ck or ck, item, "" if replaces == filename else replaces, None)
        if replaces and not same:
            st = None
            try:
                st = os.stat(old_path)
            except FileNotFoundError:
                pass                        # deleted ahead, by make_room()
            except OSError as e:
                self._note(f"The old {replaces} could not be deleted ({reason_of(e)}).")
            if st and not old_ck:
                # Let go of in another window since: no longer VEIM's to delete.
                self._note(f"{replaces} was kept: VEIM does not manage it any more.")
                landing.replaces = ""
            elif st:
                landing.deletion = _Deletion(st.st_size, st.st_mtime_ns, filename)
        self._unwritten.append(landing)
        self._apply(landing)

        # On the drive before anything is deleted: whatever happens next, the
        # new ISO is one VEIM knows, and what is left to do is written down.
        if self._note(self._write()):
            if landing.deletion:
                self._note(f"Until that works, {replaces} is kept as well.")
            return self.last_error
        # The settings first. Should the stick be pulled out in between, they
        # are not with a file that is gone.
        if self._note(self._carry_over()):
            self._note("VEIM will try again later to hand over what is set for "
                       f"{replaces or 'the old ISO'}.")
        if landing.deletion:
            try:
                self._delete_replaced(replaces)
            except OSError as e:
                log.warning(f"Could not remove old file {old_path}: {e}")
                self._note(f"The old {replaces} could not be deleted ({reason_of(e)}). "
                           "VEIM will try again later.")
        elif landing.replaces and _gone(old_path):
            self._remove_checksums(old_path)
        self._save()
        return self.last_error

    def _apply(self, landing: _Landing):
        """Put an arrived download into the records, in the place of what it
        replaces, and note what is left to do. Touches no file."""
        filename, replaces = landing.item.filename, landing.replaces
        old_ck = self.key_for_file(replaces)
        if landing.ck in self.items and self.items[landing.ck].filename.lower() not in (
                replaces.lower(), filename.lower()):
            landing.ck = self._free_key(landing.item.key, landing.item.flavor_id, filename)
        # Claim both files for this key, discarding any entry that tracked
        # them before under a different one.
        self._purge_other_entries_for_file(filename, keep_ck=landing.ck)
        self._purge_other_entries_for_file(replaces, keep_ck=landing.ck)
        self.items[landing.ck] = landing.item
        for name in [n for n in self.awaiting if n.lower() in (replaces.lower(), filename.lower())]:
            self.awaiting.discard(name)
        for name in (replaces, filename):
            self.made_room.pop(name, None)
        self.excluded.discard(filename)
        self._forget_deletion(filename)
        self.moved.pop(f"/{MANAGED_DIRNAME}/{filename}", None)
        self._inherit(landing.item.key, landing.item.flavor_id, filename)
        if replaces:
            self._hand_over(replaces, filename)
            for deletion in self.to_delete.values():
                if deletion.new.lower() == replaces.lower():
                    deletion.new = filename
            if landing.deletion and old_ck:
                self.to_delete[replaces] = replace(landing.deletion)

    def _hand_over(self, old_name: str, new_name: str):
        """Note that what is set for one ISO is to go to another."""
        old, new = f"/{MANAGED_DIRNAME}/{old_name}", f"/{MANAGED_DIRNAME}/{new_name}"
        self._retarget(old, new)
        self.moved[old] = new

    def _inherit(self, key: str, flavor_id: str, filename: str):
        """An ISO of this edition has arrived, by whatever way: what was set
        for one deleted to make room is waiting for it."""
        for name in self._made_room_for(key, flavor_id):
            del self.made_room[name]
            if name != filename:
                self._hand_over(name, filename)

    @_one_at_a_time
    def make_room(self, ck: str) -> str:
        """Delete a record's ISO ahead of the download that replaces it.

        The record stays, and with it the row and what is to go over to the
        new file, until add_or_update() or remove_entry() settles it.
        Returns "" or why the file is still there.
        """
        filename = self.items[ck].filename if ck in self.items else ""
        error = self._begin()
        if error:
            return error
        ck = self.key_for_file(filename)
        if not ck:
            return self._note(f"{filename or 'That ISO'} is not managed by VEIM any more.")
        # Remembered for the next start too: a download that is interrupted
        # is resumed then, and nothing else says what it was to replace. Before
        # the file goes, should the stick be pulled out in between; an entry
        # whose file is there after all is dropped. A full drive may have no
        # room for it, and then this is what makes some.
        self.made_room[filename] = (self.items[ck].key, self.items[ck].flavor_id)
        self._write()
        try:
            os.remove(os.path.join(self.managed_dir, filename))
        except FileNotFoundError:
            pass
        except OSError as e:
            log.error(f"Could not delete {filename} to make room: {e}")
            del self.made_room[filename]
            self._write()
            return self._note(f"Could not delete {filename}: {reason_of(e)}.")
        log.info(f"Deleted {filename} to make room for its update")
        self.awaiting.add(filename)
        self._save()
        return ""

    def _made_room_for(self, key: str, flavor_id: str) -> List[str]:
        """The ISOs deleted to make room for this edition by updates that were
        interrupted."""
        return [name for name, edition in self.made_room.items()
                if edition == (key, flavor_id) and not self._is_awaiting(name)]

    @_one_at_a_time
    def _change(self, ck: str, **values) -> str:
        """Set fields of one record. "" or why that could not be written."""
        filename = self.items[ck].filename if ck in self.items else ""
        error = self._begin()
        if error:
            return error
        ck = self.key_for_file(filename)
        if not ck:
            return self._note(f"{filename or 'That ISO'} is not managed by VEIM any more.")
        before = self.items[ck]
        self.items[ck] = replace(before, **values)
        error = self._save()
        if error:
            self.items[ck] = before
        return error

    @_one_at_a_time
    def set_display_names(self, names: Dict[str, str]) -> str:
        """Give records, by inventory key, the names the catalog has for them
        now. Returns "" or why that could not be written."""
        by_file = {self.items[ck].filename: name for ck, name in names.items() if ck in self.items}
        error = self._begin()
        if error:
            return error
        for filename, name in by_file.items():
            ck = self.key_for_file(filename)
            if ck:
                self.items[ck].display_name = name
        return self._save()

    def set_held(self, ck: str, held: bool) -> str:
        """Keep an ISO at the version it is, or let it be updated again."""
        return self._change(ck, held=held)

    def skip_version(self, ck: str, version: str) -> str:
        """Pass over one newer version; "" takes that back."""
        return self._change(ck, skipped_version=version)

    @_one_at_a_time
    def set_verified(self, ck: str, digest: str, published: str = "",
                     size_bytes: int = 0) -> str:
        """Record that the file was read back and has this SHA-256: the
        expected one, or the first one known for it. `published` is the
        project's own checksum, where that was found only now, and
        `size_bytes` the size of what was read."""
        found: Dict[str, Any] = {}
        if published:
            found.update(sha256=published, digest_is_own=False)
        elif ck in self.items and not self.items[ck].expected_digest:
            found["digest_is_own"] = True
        if size_bytes:
            found["size_bytes"] = size_bytes
        return self._change(ck, digest=digest, damaged=False,
                            verified_at=time.strftime("%Y-%m-%d %H:%M:%S"), **found)

    @_one_at_a_time
    def set_damaged(self, ck: str) -> str:
        """Record that the file was read back and is not what it should be.
        That lasts until it is downloaded again or found intact."""
        return self._change(ck, damaged=True, verified_at="")

    def size_problem(self, item: InventoryItem) -> str:
        """How the file differs from what was recorded, "" when it does not.

        Not proof of damage: somebody may have put another file there.
        """
        if self._is_awaiting(item.filename):
            return ""
        if not is_bootable(item.filename):
            # FydeOS, as VEIM up to 1.5 downloaded it: still in its archive.
            return f"Ventoy does not list {item.filename}. Download it again to get an image it does."
        try:
            size = os.path.getsize(os.path.join(self.managed_dir, item.filename))
        except FileNotFoundError:
            return f"{item.filename} is not in {MANAGED_DIRNAME} any more."
        except OSError as e:
            return f"{item.filename} could not be read: {reason_of(e)}."
        if not item.size_bytes or size == item.size_bytes:
            return ""
        now, then = _human(size), _human(item.size_bytes)
        if now == then:
            now, then = f"{size} bytes", f"{item.size_bytes} bytes"
        return f"The file is {now}, but was {then} when VEIM recorded it."

    def remove_item(self, key: str, flavor_id: str = "", delete_file: bool = True) -> str:
        return self.remove_entry(self._composite_key(key, flavor_id), delete_file)

    @_one_at_a_time
    def remove_entry(self, ck: str, delete_file: bool = True) -> str:
        """Remove the record stored under `ck`, an inventory key as found in `items`.

        A distro and flavor do not always name one record: a second ISO of the
        same pair is filed under a longer key (see _free_key). Looking that one
        up by distro and flavor finds the first ISO instead, and deletes its file.
        Returns "" or what went wrong. When only the record of a file that is
        deleted could not be written, that is in last_error alone: a record
        without a file is dropped by itself.
        """
        filename = self.items[ck].filename if ck in self.items else ""
        error = self._begin()
        if error:
            if self.unreadable and self._is_awaiting(filename) and not delete_file:
                self.items.pop(ck)          # there is no file, and none is coming
                self.awaiting = {n for n in self.awaiting if n.lower() != filename.lower()}
            return error
        path = os.path.join(self.managed_dir, filename)
        ck = self.key_for_file(filename)
        if not ck and (not filename or os.path.exists(path)):
            return self._note(f"{filename or 'That ISO'} is not managed by VEIM any more.")
        if ck and delete_file:
            try:
                os.remove(path)
                log.info(f"Deleted ISO file: {path}")
            except FileNotFoundError:
                pass
            except OSError as e:
                log.error(f"Failed to delete {path}: {e}")
                return self._note(f"Could not delete {filename}: {reason_of(e)}.")

        self.items.pop(ck, None)
        self.awaiting = {n for n in self.awaiting if n.lower() != filename.lower()}
        if delete_file:
            # Otherwise only its download failed: the next one of its kind
            # still gets what was set for it.
            self.made_room.pop(filename, None)
        self._keep_replaced_by(filename)
        error = self._save()
        return "" if ck and delete_file else error

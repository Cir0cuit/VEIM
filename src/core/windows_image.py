"""A Windows ISO made of the file Microsoft's own media tool downloads.

That .esd is renewed with every month's updates, is there for every edition and
language, and anybody can fetch it as often as they like. It is no disc, though.
Image 1 in it is the files of the disc, 2 and 3 are what the disc starts, and the
rest are the editions; put together as Microsoft's tool does, they are an ISO.

That is done on this computer, where it takes a minute or two, and the finished
ISO is copied to the drive and read back like any other copy.
"""
import contextlib
import hashlib
import os
import shutil
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QLockFile

from src.core import downloader, paths, wim
from src.core.downloader import DownloadError, DownloadTask, LocalFileTask, probe_size
from src.core.logger import log

# How much larger than the .esd the ISO is, and how much room making it takes:
# the .esd and the files of the disc at first, then those and the ISO.
ISO_FACTOR, ROOM_FACTOR = 1.17, 2.4
KEPT_DAYS = 7
# In front of the names of folders a torrent is received in, which are of no use
# once VEIM has ended.
STAGING_PREFIX, STAGING_DAYS = "torrent-", 0.25
MEDIA, FIRST_EDITION = 1, 4
STARTS = (2, 3)


def work_folder() -> str:
    return os.path.join(paths.user_data_dir(), "windows")


def _remove(folder: str) -> None:
    shutil.rmtree(folder, ignore_errors=True)


# The work folders in use here. Another VEIM's are told by their lock.
_busy: set = set()
_lock = threading.Lock()


class _Claim:
    """The right to work in a folder: one for each address, whatever drive the
    ISO is for."""

    def __init__(self, work: str):
        self.work, self._file, self.held = work, None, False

    def take(self) -> bool:
        with _lock:
            if self.held or self.work in _busy:
                return self.held
            lock = downloader._process_lock(downloader._path_key(self.work))
            if lock is not None and not lock.tryLock(0) \
                    and lock.error() == QLockFile.LockError.LockFailedError:
                return False
            _busy.add(self.work)
            self._file, self.held = lock, True
            return True

    def release(self) -> None:
        with _lock:
            if self.held:
                _busy.discard(self.work)
                if self._file is not None:
                    self._file.unlock()
                self.held = False


def tidy() -> None:
    """Remove what was begun long ago and never gone on with."""
    try:
        entries = [entry.path for entry in os.scandir(work_folder())]
    except OSError:
        return
    for path in entries:
        claim = _Claim(path)
        try:
            newest = max((f.stat().st_mtime for f in os.scandir(path)), default=0)
            staging = os.path.basename(path).startswith(STAGING_PREFIX)
            days = STAGING_DAYS if staging else KEPT_DAYS
            if time.time() - newest > days * 86400 and claim.take():
                _remove(path)
        except OSError as e:
            log.info(f"Could not look into {path}: {e}")
        finally:
            claim.release()


def unpack_esd(esd: str, folder: str, step: Callable[[float], None]) -> None:
    """The files of the disc, from the .esd."""
    with wim.Wim(esd, step=lambda fraction: step(0.0)) as source:
        if len(source.images) < FIRST_EDITION:
            raise wim.WimError("it holds no edition of Windows")
        os.makedirs(folder)
        source.extract(MEDIA, folder)
        sources = os.path.join(folder, "sources")
        source.export(list(STARTS), os.path.join(sources, "boot.wim"), wim.LZX, boot=STARTS[-1],
                      step=lambda fraction: step(0.4 * fraction))
        source.export(list(range(FIRST_EDITION, len(source.images) + 1)),
                      os.path.join(sources, "install.esd"), wim.LZMS,
                      step=lambda fraction: step(0.4 + 0.6 * fraction))


def write_iso(folder: str, path: str, label: str, step: Callable[[float], None]) -> None:
    """A UDF disc of `folder` that starts with a BIOS and with UEFI, laid out
    as Microsoft's own."""
    import pycdlib

    iso = pycdlib.PyCdlib()
    iso.new(udf="2.60", vol_ident=label, interchange_level=3)
    try:
        def add(at: str, udf: str) -> None:
            for entry in sorted(os.scandir(at), key=lambda e: e.name.lower()):
                if entry.is_dir():
                    iso.add_directory(udf_path=f"{udf}/{entry.name}")
                    add(entry.path, f"{udf}/{entry.name}")
                else:
                    iso.add_file(entry.path, udf_path=f"{udf}/{entry.name}")
        add(folder, "")
        bios = os.path.join(folder, "boot", "etfsboot.com")
        uefi = os.path.join(folder, "efi", "microsoft", "boot", "efisys.bin")
        if os.path.exists(bios):        # not on one for ARM64
            iso.add_file(bios, iso_path="/ETFSBOOT.COM;1")
            iso.add_eltorito("/ETFSBOOT.COM;1", bootcatfile="/BOOT.CAT;1", boot_load_size=8)
            iso.add_file(uefi, iso_path="/EFISYS.BIN;1")
            iso.add_eltorito("/EFISYS.BIN;1", efi=True, platform_id=0xEF, boot_load_size=1)
        else:
            iso.add_file(uefi, iso_path="/EFISYS.BIN;1")
            iso.add_eltorito("/EFISYS.BIN;1", bootcatfile="/BOOT.CAT;1", efi=True,
                             platform_id=0xEF, boot_load_size=1)
        iso.write(path, progress_cb=lambda done, total: step(done / total if total else 0.0))
    finally:
        iso.close()


@dataclass(frozen=True)
class _Stage:
    """A part of making and copying an ISO, and its share of the whole."""
    step: str
    doing: str
    start: float
    end: float


# By how long each takes, roughly: the connection and the stick decide.
_DOWNLOAD = _Stage("Step 1 of 3", "Downloading", 0.0, 0.55)
_CHECK = _Stage("Step 1 of 3", "Verifying the download", 0.55, 0.57)
_REPAIR = _Stage("Step 1 of 3", "Repairing the download", 0.57, 0.6)
_UNPACK = _Stage("Step 2 of 3", "Making the ISO", 0.6, 0.7)
_MAKE = _Stage("Step 2 of 3", "Making the ISO", 0.7, 0.75)
_COPY = _Stage("Step 3 of 3", "Copying to the drive", 0.75, 0.93)
_VERIFY = _Stage("Step 3 of 3", "Verifying the copy", 0.93, 1.0)


class _EsdDownload(DownloadTask):
    """Checked against a SHA-1 where that is all Microsoft lists."""
    sha1 = ""

    def _verify(self) -> None:
        if self.sha256 or not self.sha1:
            super()._verify()
            return
        digest, done = hashlib.sha1(), 0
        step = self._phase_steps(self._verifying, "verifying", self.downloaded_bytes)
        with self._on_drive("read from"), open(self.part_path, "rb") as f:
            for block in iter(lambda: f.read(downloader.BLOCK_BYTES), b""):
                digest.update(block)
                done += len(block)
                step(done)
        if digest.hexdigest() != self.sha1:
            log.warning(f"SHA-1 of {self.part_path} is {digest.hexdigest()}, and should be {self.sha1}")
            raise downloader.ChecksumError("The download does not match Microsoft's checksum, so "
                                           "it was discarded. Try again.")


class EsdTask(LocalFileTask):
    """As DownloadTask, with the address of a .esd as `url`.

    What is there of it stays on this computer until the ISO is on the drive,
    so a pause, a lost drive or a restart costs none of the download."""

    def __init__(self, url: str, dest_path: str, sha1: str = "", **kwargs):
        super().__init__(url, dest_path, **kwargs)
        # Published for the .esd, not for the ISO nobody has seen before.
        self._published, self._sha1, self.sha256 = self.sha256, sha1.strip().lower(), ""
        name = hashlib.sha256(url.encode()).hexdigest()[:16]
        self._work = os.path.join(work_folder(), name)
        self._esd = os.path.join(self._work, "windows.esd")
        self._iso = os.path.join(self._work, "windows.iso")
        self.source_path = self._iso
        self._disc = os.path.join(self._work, "disc")
        # There once all of it is unpacked, and gone before any of it is.
        self._disc_ready = os.path.join(self._work, "disc.ready")
        self._unchecked = os.path.join(self._work, "windows.esd.new")
        self._claim = _Claim(self._work)
        self._inner: Optional[DownloadTask] = None
        self._stage = _DOWNLOAD

    def _report(self, note: str = "", phase: str = "", fraction: Optional[float] = None) -> None:
        stage, done = self._stage, fraction
        if done is None:
            done = self.downloaded_bytes / self.total_bytes if self.total_bytes else 0.0
        self.step, self.doing = stage.step, stage.doing
        # A check after a repair is the second one: the bar waits for it.
        self.overall = max(self.overall or 0.0,
                           stage.start + (stage.end - stage.start) * min(max(done, 0.0), 1.0))
        super()._report(note, phase, fraction)

    def _enter(self, stage: _Stage) -> None:
        self._stage = stage
        if stage in (_UNPACK, _MAKE, _COPY):
            self.downloaded_bytes = self.total_bytes = 0    # those of the step before

    @property
    def can_pause(self) -> bool:
        return True

    @property
    def stalled_seconds(self) -> float:
        inner = self._inner
        return inner.stalled_seconds if inner is not None else 0.0

    def try_out(self) -> str:
        """Also whether it can be made here: the old ISO may go for this."""
        try:
            self._check_tools()
            if not (os.path.exists(self._iso) or os.path.exists(self._disc_ready)):
                self._check_room()
        except DownloadError as e:
            return str(e)
        return super().try_out()

    @staticmethod
    def _check_tools() -> None:
        if not wim.can_make_iso():
            raise DownloadError("This copy of VEIM came without what it takes to make a "
                                "Windows ISO.")

    def size(self) -> int:
        """About how large the ISO will be."""
        return int(probe_size(self.url, session=self.session) * ISO_FACTOR)

    def _receive(self) -> None:
        self._check_tools()
        if not self._claim.take():
            raise DownloadError("This ISO is being made for another drive right now. Start it "
                                "again when that is done.")
        tidy()
        if not os.path.exists(self._iso):
            if not os.path.exists(self._disc_ready):
                if not os.path.exists(self._esd):
                    self._check_room()
                    self._fetch_esd()
                self._unpack_esd()
            self._make_iso()
        self._enter(_COPY)
        super()._receive()

    def _verify(self) -> None:
        self._enter(_VERIFY)
        super()._verify()

    def _check_room(self) -> None:
        try:
            os.makedirs(self._work, exist_ok=True)
            free = shutil.disk_usage(self._work)[2]
        except OSError as e:
            raise DownloadError(f"Could not write to {self._work}: {e.strerror or e}") from e
        needed = int(probe_size(self.url, session=self.session) * ROOM_FACTOR)
        for there in (self._unchecked, self._unchecked + downloader.PART_SUFFIX, self._esd):
            with contextlib.suppress(OSError):
                needed -= os.path.getsize(there)
        free -= downloader.reserved_bytes(except_task=self, folder=self._work)
        if free < needed:
            raise downloader.InsufficientSpaceError(
                f"Making this ISO takes {downloader._gb(needed)} on this computer for a while, "
                f"and {os.path.splitdrive(self._work)[0] or 'its disk'} has "
                f"{downloader._gb(free)} free.")

    def _fetch_esd(self) -> None:
        if not os.path.exists(self._unchecked):
            self._download()
        os.replace(self._unchecked, self._esd)

    def _download(self) -> None:
        inner = self._inner = _EsdDownload(self.url, self._unchecked, session=self.session,
                                           sha256=self._published)
        inner.sha1 = self._sha1
        ended = []

        def mirror(task: DownloadTask) -> None:
            self.downloaded_bytes, self.total_bytes = task.downloaded_bytes, task.total_bytes
            if task.phase == "verifying":
                self._stage = _REPAIR if task.note.startswith("Repairing") else _CHECK
            self._report(task.note, task.phase, task.phase_fraction)
            self.speed_mbps, self.eta_seconds, self.pace = task.speed_mbps, task.eta_seconds, task.pace
            if self._progress_cb and not self.halted and task.speed_mbps:
                self._progress_cb(self)
        inner.start_async(mirror, lambda *outcome: ended.append(outcome))
        while not inner.done.wait(0.1):
            if self.halted:
                inner.stop()
        self._inner = None
        self._check_halted()
        ok, said = ended[0]
        if not ok:
            raise DownloadError(said.replace("the drive", "this computer's disk")
                                .replace("The drive", "This computer's disk"))

    def _unpack_esd(self) -> None:
        unfinished = self._disc + ".tmp"
        self._remove_disc()
        _remove(unfinished)
        self._enter(_UNPACK)
        try:
            step = self._phase_steps("Unpacking Windows", "unpacking", 1000)
            unpack_esd(self._esd, unfinished, lambda fraction: step(int(fraction * 1000)))
            os.replace(unfinished, self._disc)
            with open(self._disc_ready, "wb"):
                pass
            # All of it is in there, and the ISO needs the room.
            os.remove(self._esd)
        except wim.WimError as e:
            log.warning(f"{self.url} cannot be unpacked: {e}")
            if not e.bad_input:
                raise DownloadError("Could not make the ISO on this computer. Its disk may be "
                                    "full: what was downloaded is kept.") from e
            with contextlib.suppress(OSError):
                os.remove(self._esd)
            raise DownloadError("What Microsoft sent could not be unpacked, so it was discarded. "
                                "Start it again.") from e
        except OSError as e:
            raise self._could_not(e) from e
        finally:
            _remove(unfinished)

    def _make_iso(self) -> None:
        unfinished = self._iso + ".tmp"
        self._enter(_MAKE)
        try:
            step = self._phase_steps("Making the ISO", "unpacking", 1000)
            write_iso(self._disc, unfinished, "WINDOWS",
                      lambda fraction: step(int(fraction * 1000)))
            with open(unfinished, "r+b") as f:
                downloader.flush_to_drive(f)
            os.replace(unfinished, self._iso)
            self._remove_disc()
        except OSError as e:
            raise self._could_not(e) from e
        finally:
            with contextlib.suppress(OSError):
                os.remove(unfinished)

    @staticmethod
    def _could_not(exc: OSError) -> DownloadError:
        return DownloadError(f"Could not make the ISO on this computer: {exc.strerror or exc}")

    # ------------------------------------------------- what is left behind

    def _remove_disc(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.remove(self._disc_ready)
        _remove(self._disc)

    def _remove_work(self) -> None:
        """Unless another task is at work in there."""
        if not self._claim.take():
            return
        with contextlib.suppress(OSError):
            self._remove_disc()
        _remove(self._work)

    def _leave_path(self, success: bool) -> None:
        try:
            if (success or self.is_cancelled) and self._claim.held:
                self._remove_work()
        finally:
            self._claim.release()
        super()._leave_path(success)

    def _give_up(self) -> None:
        super()._give_up()
        if not self._refused:
            self._remove_work()
            self._claim.release()

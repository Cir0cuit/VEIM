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
import time
from typing import Callable, Optional

from src.core import downloader, paths, wim
from src.core.downloader import DownloadError, DownloadTask, LocalFileTask, probe_size
from src.core.logger import log

# How much larger than the .esd the ISO is, and how much room making it takes:
# the .esd and the files of the disc at first, then those and the ISO.
ISO_FACTOR, ROOM_FACTOR = 1.17, 2.4
KEPT_DAYS = 7
MEDIA, FIRST_EDITION = 1, 4
STARTS = (2, 3)


def work_folder() -> str:
    return os.path.join(paths.user_data_dir(), "windows")


def _remove(folder: str) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def _tidy(keep: str) -> None:
    """Remove what was begun long ago and never gone on with."""
    with contextlib.suppress(OSError):
        for entry in os.scandir(work_folder()):
            newest = max((f.stat().st_mtime for f in os.scandir(entry.path)), default=0)
            if entry.path != keep and time.time() - newest > KEPT_DAYS * 86400:
                _remove(entry.path)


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

    @property
    def can_pause(self) -> bool:
        return True

    def size(self) -> int:
        """About how large the ISO will be."""
        return int(probe_size(self.url, session=self.session) * ISO_FACTOR)

    def _receive(self) -> None:
        if not wim.can_make_iso():
            raise DownloadError("This copy of VEIM came without what it takes to make a "
                                "Windows ISO.")
        _tidy(keep=self._work)
        if not os.path.exists(self._iso):
            if not os.path.exists(self._disc):
                if not os.path.exists(self._esd):
                    self._check_room()
                    self._fetch_esd()
                self._unpack_esd()
            self._make_iso()
        super()._receive()

    def _check_room(self) -> None:
        try:
            os.makedirs(self._work, exist_ok=True)
            free = shutil.disk_usage(self._work)[2]
        except OSError as e:
            raise DownloadError(f"Could not write to {self._work}: {e.strerror or e}") from e
        needed = int(probe_size(self.url, session=self.session) * ROOM_FACTOR)
        if free < needed:
            raise downloader.InsufficientSpaceError(
                f"Making this ISO takes {downloader._gb(needed)} on this computer for a while, "
                f"and {os.path.splitdrive(self._work)[0] or 'its disk'} has "
                f"{downloader._gb(free)} free.")

    def _fetch_esd(self) -> None:
        inner = DownloadTask(self.url, self._esd, session=self.session, sha256=self._published)
        ended = []

        def mirror(task: DownloadTask) -> None:
            self.downloaded_bytes, self.total_bytes = task.downloaded_bytes, task.total_bytes
            self._report(task.note, task.phase, task.phase_fraction)
            self.speed_mbps, self.eta_seconds, self.pace = task.speed_mbps, task.eta_seconds, task.pace
            if self._progress_cb and not self.halted and task.speed_mbps:
                self._progress_cb(self)
        inner.start_async(mirror, lambda *outcome: ended.append(outcome))
        while not inner.done.wait(0.1):
            if self.halted:
                inner.stop()
        self._check_halted()
        ok, said = ended[0]
        if not ok:
            raise DownloadError(said.replace("the drive", "this computer's disk")
                                .replace("The drive", "This computer's disk"))
        if self._sha1 and self._sha1_of_esd() != self._sha1:
            os.remove(self._esd)
            raise DownloadError("The download does not match Microsoft's checksum, so it was "
                                "discarded. Try again.")

    def _sha1_of_esd(self) -> str:
        digest, done = hashlib.sha1(), 0
        step = self._phase_steps("Verifying the download", "verifying", os.path.getsize(self._esd))
        with open(self._esd, "rb") as f:
            for block in iter(lambda: f.read(downloader.BLOCK_BYTES), b""):
                digest.update(block)
                done += len(block)
                step(done)
        return digest.hexdigest()

    def _unpack_esd(self) -> None:
        unfinished = self._disc + ".tmp"
        _remove(unfinished)
        try:
            step = self._phase_steps("Unpacking Windows", "unpacking", 1000)
            unpack_esd(self._esd, unfinished, lambda fraction: step(int(fraction * 1000)))
            os.replace(unfinished, self._disc)
            # All of it is in there, and the ISO needs the room.
            os.remove(self._esd)
        except wim.WimError as e:
            log.warning(f"{self.url} cannot be unpacked: {e}")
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
        try:
            step = self._phase_steps("Making the ISO", "unpacking", 1000)
            write_iso(self._disc, unfinished, "WINDOWS",
                      lambda fraction: step(int(fraction * 1000)))
            os.replace(unfinished, self._iso)
            _remove(self._disc)
        except OSError as e:
            raise self._could_not(e) from e
        finally:
            with contextlib.suppress(OSError):
                os.remove(unfinished)

    @staticmethod
    def _could_not(exc: OSError) -> DownloadError:
        return DownloadError(f"Could not make the ISO on this computer: {exc.strerror or exc}")

    # ------------------------------------------------- what is left behind

    def _leave_path(self, success: bool) -> None:
        if success or self.is_cancelled:
            _remove(self._work)
        super()._leave_path(success)

    def _give_up(self) -> None:
        super()._give_up()
        if not self._refused:
            _remove(self._work)

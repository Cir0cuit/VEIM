"""Downloads of compressed images, unpacked while they arrive.

Ventoy boots an image, not an archive. Storing the archive first would need
room for both on the drive and write everything twice, so what arrives is
unpacked in memory and only the image is written.

A decompressor cannot be stored and gone on with later. A connection that
drops does not matter, because the decompressor outlives it; after a pause or
a restart the download starts over, and nothing unfinished is kept.
"""
import bz2
import contextlib
import hashlib
import io
import lzma
import os
import re
import struct
import time
import zipfile
import zlib
from typing import Iterator, NamedTuple, Optional

import requests

from src.core import downloader
from src.core.downloader import (
    ABOUT_FIELDS, BLOCK_BYTES, COPY_INFIX, REPLACES, TIMEOUTS, ArchiveError, ChecksumError,
    DownloadTask)
from src.core.logger import log
from src.core.ventoy_config import is_bootable

FORMATS = ("zip", "gz", "xz", "bz2")
DAMAGED = ("The download is damaged and could not be unpacked, so it was discarded. "
           "Start it again.")


# ------------------------------------------------------------ decompressors

class _Stored:
    """A zip member that is not compressed, behind the others' interface."""
    eof = needs_input = False
    unused_data = b""

    def __init__(self):
        self._kept = b""

    def decompress(self, data: bytes, limit: int) -> bytes:
        data = self._kept + data
        self._kept = data[limit:]
        self.needs_input = not self._kept
        return data[:limit]


class _Zlib:
    """zlib's decompressor with the interface lzma's and bz2's have."""

    def __init__(self, wbits: int):
        self._z = zlib.decompressobj(wbits)

    eof = property(lambda self: self._z.eof)
    unused_data = property(lambda self: self._z.unused_data)
    needs_input = property(lambda self: not self._z.unconsumed_tail)

    def decompress(self, data: bytes, limit: int) -> bytes:
        return self._z.decompress(self._z.unconsumed_tail + data, limit)


class Unpacker:
    """Turns the bytes of a compressed file into those of the image, however
    they are cut up. A file can be several compressed ones in a row."""

    ERRORS = (zlib.error, lzma.LZMAError, OSError, EOFError, ValueError)

    def __init__(self, kind: str):
        self._new = {"gz": lambda: _Zlib(31), "xz": lzma.LZMADecompressor,
                     "bz2": bz2.BZ2Decompressor, "deflate": lambda: _Zlib(-15),
                     "stored": _Stored}[kind]
        self._single = kind in ("deflate", "stored")
        self._kind, self._stream, self._any = kind, self._new(), False

    def feed(self, data: bytes) -> Iterator[bytes]:
        """In blocks: a few bytes can stand for gigabytes of zeros."""
        while True:
            if self._stream.eof:
                if self._single:
                    return
                data = (self._stream.unused_data + data)
                if self._kind != "bz2":
                    data = data.lstrip(b"\0")       # padding between two or at the end
                if not data:
                    return
                self._stream, self._any = self._new(), False
            self._any = self._any or bool(data)
            block = self._stream.decompress(data, BLOCK_BYTES)
            data = b""
            if block:
                yield block
            if not self._stream.eof and self._stream.needs_input and len(block) < BLOCK_BYTES:
                return

    @property
    def finished(self) -> bool:
        return self._stream.eof or (not self._any and self._kind != "deflate") \
            or self._kind == "stored"


# -------------------------------------------------------------- what is there

# An image says how large it is within that many bytes.
STATED_WITHIN = 40 * 1024


def image_size(start: bytes) -> int:
    """How large the image is that begins with `start`, as far as it says: by
    its partition table or, for an ISO, its volume descriptor. 0 if it does not.
    gzip records a size too, but not one above 4 GB."""
    if start[512:520] == b"EFI PART" and len(start) >= 552:
        return (struct.unpack_from("<Q", start, 512 + 32)[0] + 1) * 512
    if start[32769:32774] == b"CD001" and len(start) >= 32768 + 84:
        return struct.unpack_from("<I", start, 32768 + 80)[0] * 2048
    if start[510:512] == b"\x55\xaa":
        ends = [sum(struct.unpack_from("<II", start, 446 + 16 * i + 8)) for i in range(4)
                if start[446 + 16 * i + 4]]
        return max(ends, default=0) * 512
    return 0


class _Remote(io.RawIOBase):
    """A file on a server, read in ranges: enough for zipfile to list it."""

    def __init__(self, task: "UnpackingTask"):
        self._task, self._at = task, 0
        self.error = None           # zipfile makes a damaged archive of it
        with task._range(0, 0) as resp:
            span = task._content_range(resp)
        if not span or not span[1]:
            raise OSError("no ranges")
        self.size = span[1]

    def seekable(self):
        return True

    def readable(self):
        return True

    def seek(self, offset, whence=0):
        self._at = max(0, offset + (0, self._at, self.size)[whence])
        return self._at

    def tell(self):
        return self._at

    def readinto(self, buffer):
        count = min(len(buffer), self.size - self._at)
        if count <= 0:
            return 0
        try:
            with self._task._range(self._at, self._at + count - 1) as resp:
                data = resp.content
            if len(data) != count:
                raise OSError("a range of another length")
        except OSError as e:        # requests' errors are among them
            self.error = e
            raise
        buffer[:count] = data
        self._at += count
        return count


class Member(NamedTuple):
    start: int              # of its data in the archive
    packed: int
    size: int
    crc: int
    kind: str


def member_of(archive: zipfile.ZipFile, wanted: str) -> zipfile.ZipInfo:
    """The image in the archive: the one whose name matches `wanted`, or the
    only one there is."""
    names = [m for m in archive.infolist() if not m.is_dir() and
             (re.fullmatch(wanted, m.filename, re.I) if wanted else is_bootable(m.filename))]
    if len(names) != 1:
        raise ArchiveError("The archive does not hold the one image it should, but "
                           f"{len(names)} of them.")
    return names[0]


class UnpackingTask(DownloadTask):
    """As DownloadTask, for an image inside `archive`. The checksum is that of
    the file which is downloaded, not of the image in it."""

    # As a copy: nothing can go on with what a VEIM that was killed left.
    _resumes = False
    _infix = COPY_INFIX
    _disconnected = f"{downloader.DISCONNECTED} The download then starts over."

    def __init__(self, *args, member: str = "", sha1: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self._sha1 = sha1.strip().lower()
        self._wanted = member
        self._got = 0                   # bytes of the archive, all attempts together
        self._written = 0
        self._published = self.sha256
        self._stream = None             # the bytes of the image, going on over reconnects
        self._size = 0                  # of the image, once known
        self._out = None

    # ------------------------------------------------------ zip archives

    def _range(self, first: int, last: int):
        """A part of the file. Raises unless exactly that is what comes."""
        headers = {**downloader._headers_for(self.url), "Range": f"bytes={first}-{last}"}
        resp = self.session.get(self.url, headers=headers, timeout=TIMEOUTS, stream=True)
        if resp.status_code != 206:
            resp.close()
            resp.raise_for_status()
            raise OSError("no ranges")
        return resp

    def _find_member(self) -> Optional[Member]:
        """Where in the archive the image is, or None when the server sends
        whole files only."""
        remote = None
        try:
            remote = _Remote(self)
            with zipfile.ZipFile(io.BufferedReader(remote, 64 * 1024)) as archive:
                info = member_of(archive, self._wanted)
            with self._range(info.header_offset, info.header_offset + 29) as resp:
                name, extra = struct.unpack("<HH", resp.content[26:30])
        except (OSError, zipfile.BadZipFile) as e:
            cause = getattr(remote, "error", None) or e
            if isinstance(cause, requests.exceptions.RequestException):
                raise cause
            if isinstance(cause, zipfile.BadZipFile):
                raise ArchiveError(DAMAGED) from e
            e = cause
            log.info(f"{self.url} is stored before it is unpacked: {e}")
            return None
        kind = {zipfile.ZIP_DEFLATED: "deflate", zipfile.ZIP_STORED: "stored"}.get(info.compress_type)
        if kind is None or info.flag_bits & 1:
            raise ArchiveError("The archive is packed in a way VEIM cannot unpack.")
        return Member(info.header_offset + 30 + name + extra, info.compress_size, info.file_size,
                      info.CRC, kind)

    def _choose(self, archive: zipfile.ZipFile) -> zipfile.ZipInfo:
        return member_of(archive, self._wanted)

    @staticmethod
    def _is_encoded(resp) -> bool:
        """Never: some servers name the compression of a .gz itself here. What
        comes is taken as it is."""
        return False

    def size(self) -> int:
        """How much room the image needs, 0 when that cannot be learnt: its
        archive says little about it. Not while the transfer runs."""
        try:
            if self.archive == "zip":
                member = self._find_member()
                return member.size if member else 0
            unpacker, start = Unpacker(self.archive), b""
            with contextlib.closing(self._request(0)) as resp:
                resp.raise_for_status()
                self._refuse_web_page(resp)
                for chunk in self._body(resp):
                    for block in unpacker.feed(chunk):
                        start += block
                        if len(start) >= STATED_WITHIN:
                            return image_size(start)
            return image_size(start)
        except (requests.exceptions.RequestException, downloader.DownloadError,
                *Unpacker.ERRORS) as e:
            log.warning(f"Could not learn the size of the image in {self.url}: {e}")
            return 0

    # ------------------------------------------------------ the transfer

    def _receive(self) -> None:
        self._got = self._written = self._size = 0
        self.archive = self.archive or self._kind
        self._kind = self.archive
        if self._kind not in FORMATS:
            raise ArchiveError("The archive is packed in a way VEIM cannot unpack.")
        member = None
        if self._kind == "zip":
            self._report("Looking into the archive…")
            member = self._retried(self._find_member)
            if member is None:
                super()._receive()      # and _place() unpacks it
                return
        self._packed_hash, self._packed_sha1 = hashlib.sha256(), hashlib.sha1()
        self._image_hash = hashlib.sha256()
        self._crc = 0
        self._member = member
        self._size = member.size if member else 0
        self._unpacker = Unpacker(member.kind if member else self._kind)
        self._meta = {"total": 0, **{k: str(self.about.get(k) or "") for k in ABOUT_FIELDS},
                      REPLACES: self.about.get(REPLACES)}
        if self._size:
            self._check_space(self._size, on_drive=self._size_on_drive())
        with self._open_part(0) as out:
            self._out, self._unflushed = out, 0
            self._flush_at = downloader.FIRST_FLUSH_BYTES
            self._save_meta(0)
            self._retried(self._fetch_rest)
            self._report("Finishing writing to the drive…", "flushing")
            self._flush(out)
        self._check_result()

    _kind = ""

    def _retried(self, action):
        """Do it, again after each lost connection, by DownloadTask's rules."""
        failures = 0
        while True:
            self._check_halted()
            before = self._got
            self._answered = False
            try:
                return action()
            except (requests.exceptions.RequestException, downloader._TransferCutShort) as e:
                self._check_halted()
                failures = 1 if self._got > before else failures + 1
                status = getattr(getattr(e, "response", None), "status_code", None)
                delays = downloader.RETRY_DELAYS_SECONDS
                log.warning(f"Download interrupted at {self._got} (attempt {failures}): {e}")
                if failures > len(delays) or not self._worth_retrying(e, status):
                    raise downloader.DownloadError(downloader.describe_failure(e, self.url)) from e
                self._wait_before_retry(max(delays[failures - 1], self._retry_after(e)), failures,
                                        len(delays), self._what_happened(e, status))

    def _fetch_rest(self) -> None:
        """One connection: from where the last one ended, to the end."""
        if self._got and self._got == self.total_bytes:
            return
        resp = self._request(self._got)
        try:
            if self._got and (resp.status_code == 416 or (
                    resp.status_code == 206 and not self._continues(resp, self._got))):
                raise ArchiveError("The file on the server changed while it was being downloaded. "
                                   "Start it again.")
            resp.raise_for_status()
            self._refuse_web_page(resp)
            skip = 0
            if self._got and resp.status_code == 200:
                skip = self._got        # all of it again: what is unpacked already is passed over
            if not self._got:
                self.total_bytes = self._announced_length(resp)
                self._meta.update({"total": self.total_bytes, "sha256": self.sha256,
                                   "etag": resp.headers.get("ETag") or "",
                                   "last_modified": resp.headers.get("Last-Modified") or ""})
            self._meter.reset()
            self._report()
            for chunk in downloader._read_ahead(self._body(resp), self._check_halted):
                self._check_halted()
                if skip:
                    passed = min(skip, len(chunk))
                    chunk, skip = chunk[passed:], skip - passed
                if chunk:
                    self._take(chunk)
        finally:
            resp.close()
        if self.total_bytes and self._got < self.total_bytes:
            raise downloader._TransferCutShort("The mirror ended the download too early. "
                                               "Try again later.")

    def _take(self, chunk: bytes) -> None:
        at = self._got
        self._meter.update(at + len(chunk))
        self._packed_hash.update(chunk)
        if self._sha1:
            self._packed_sha1.update(chunk)
        began = time.monotonic()
        if self._member:
            start, end = self._member.start, self._member.start + self._member.packed
            packed = chunk[max(start - at, 0):max(end - at, 0)]
        else:
            packed = chunk
        if packed:
            try:
                for block in self._unpacker.feed(packed):
                    self._check_halted()
                    self._write(block)
            except Unpacker.ERRORS as e:
                log.warning(f"{self.url} cannot be unpacked at {at}: {e!r}")
                raise ArchiveError(DAMAGED) from e
        self._meter.wrote(time.monotonic() - began)
        self._got = self.downloaded_bytes = at + len(chunk)
        if self._unflushed >= self._flush_at:
            began = time.monotonic()
            took = self._flush(self._out)
            self._meter.flushed(time.monotonic() - began, max(self._got - self._flushed_at, 1))
            self._flush_at = downloader._next_flush(self._unflushed, took)
            self._flushed_at, self._unflushed = self._got, 0
        self._measure(0)

    _flushed_at = 0

    def _write(self, block: bytes) -> None:
        if not self._written and not self._size:
            self._size = image_size(block)
            if self._size:
                self._check_space(self._size, on_drive=self._size_on_drive())
        with self._on_drive():
            self._out.write(block)
        self._image_hash.update(block)
        self._crc = zlib.crc32(block, self._crc)
        self._written += len(block)
        self._unflushed += len(block)

    def _measure(self, unflushed: int) -> None:
        super()._measure(unflushed)
        # What is still to be written, not what is still to come.
        if self._size:
            downloader.reserve(self, self._size - self._written)

    def _check_result(self) -> None:
        if self._published and self._packed_hash.hexdigest() != self._published:
            raise ChecksumError(self._mismatch(self._published, self._packed_hash.hexdigest()))
        if self._sha1 and self._packed_sha1.hexdigest() != self._sha1:
            raise ChecksumError(self._mismatch(self._sha1, self._packed_sha1.hexdigest()))
        member = self._member
        if not self._unpacker.finished or not self._written or (
                member and (self._written, self._crc) != (member.size, member.crc)):
            self._discard()
            raise ArchiveError(DAMAGED)
        # From here on it is an image like any other, but for the checksum.
        self.archive, self.sha256 = "", ""
        self._hash, self._hashed = self._image_hash, self._written
        self.downloaded_bytes = self._written
        self.total_bytes = self._written

"""Putting an image on the drive: downloads, and copies of local files.

A transfer writes `<image>.part`, with what is known about it beside it in
`<image>.meta.part`. Once every byte is there it is flushed to the drive,
checked, and only then renamed to the image. Two rules hold throughout: an
image is never replaced by something that did not pass its checks, and once
every byte has arrived no error leads to another download of the same bytes.
"""
import contextlib
import ctypes
import email.utils
import errno
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import stat
import statistics
import sys
import threading
import time
import zipfile
import zlib
from collections import deque
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple, TypeVar
from urllib.parse import urlparse

import requests
import urllib3
from PySide6.QtCore import QLockFile

from src.core import paths
from src.core.drive import max_file_size
from src.core.logger import log
from src.core.recipe_base import ScrapeError
from src.core.ventoy_config import is_bootable

# How far back the speed looks; a single chunk-to-chunk sample measures TCP
# jitter, not throughput.
SPEED_MEMORY_SECONDS = 20.0

# What one silence of the mirror counts for at most. It tells that something
# stopped, not how fast the rest will come.
SILENCE_SECONDS = 5.0

# How often the UI is told about progress.
PROGRESS_INTERVAL_SECONDS = 0.5

# Before that much has been measured, no time left is told: what arrives first
# goes to the system's memory, and says nothing about the drive.
ETA_AFTER_SECONDS = 2.0
ETA_WITHOUT_FLUSH_SECONDS = 10.0

CHUNK_BYTES = 128 * 1024
# Where only a full chunk can be waited for: a slow mirror needs seconds for it.
SMALL_CHUNK_BYTES = 8 * 1024
BLOCK_BYTES = 1024 * 1024

# Seconds to connect, and seconds of silence before a read is given up. A
# blocked read cannot be interrupted from another thread, so this is also how
# long a cancelled transfer can hold its file; giving up costs little, because
# the next attempt resumes.
TIMEOUTS = (20, 20)

# Pauses before each retry of a transfer that stopped without making
# progress. A dropped Wi-Fi link or a router coming back takes tens of
# seconds; retrying four times inside six seconds was giving up in the
# middle of that. An attempt that did move the file forward resets the
# count: a flaky link that stalls every few hundred megabytes is not four
# failures, it is one download that needs resuming.
RETRY_DELAYS_SECONDS = (2, 5, 10, 20)

# The longest a mirror's Retry-After is followed.
RETRY_AFTER_LIMIT_SECONDS = 120

# How much may sit in the system's write cache. Without this most of an ISO
# could still be in memory at the end, and the last flush - which cannot be
# cancelled - took minutes.
FLUSH_EVERY_BYTES = 64 * 1024 * 1024
# With this much received before damaged data ended a connection, the download
# goes on at once.
SOME_PROGRESS_BYTES = 1024 * 1024
# How much a download takes in while the drive is busy with what came before.
READ_AHEAD_BYTES = 24 * 1024 * 1024
# A flush that comes this long after the last one does not wait to be larger.
FLUSH_AT_LEAST_SECONDS = 1.0
# A file that arrived damaged is compared with the server's in blocks of this
# size. Each that differs is fetched up to REPAIR_TRIES times more. With more
# than REPAIR_AT_MOST of them, and a quarter of all, it is another file.
REPAIR_BLOCK_BYTES = 1024 * 1024
REPAIR_TRIES = 6
REPAIR_AT_MOST = 32
# The first one comes sooner: it shows how fast the drive is.
FIRST_FLUSH_BYTES = 8 * 1024 * 1024
SMALLEST_FLUSH_BYTES = 4 * 1024 * 1024
# The others are as large as the drive writes in about this time, up to
# FLUSH_EVERY_BYTES: until it is through with one, it answers nobody.
FLUSH_SECONDS = 0.3
# How long a flush holds back for somebody who only has a word for the drive.
GIVE_WAY_SECONDS = 3.0
# How old what the sidecar says may get while a download runs.
RECORD_SECONDS = 5.0

# How long a file another program holds open is waited for.
IN_USE_PATIENCE_SECONDS = 10

# Added to the image's name. They end in ".part" so that every VEIM version
# leaves both alone.
PART_SUFFIX = ".part"
META_SUFFIX = ".meta.part"
# Between the image's name and those for a copy: an unfinished one is no
# beginning of a download, and VEIM 1.3 goes on with any "<image>.part".
COPY_INFIX = ".copy"

T = TypeVar("T")

_lock = threading.Lock()        # guards the two dicts below and each task's flags

# Bytes each running transfer still has to write, by task. A free-space check
# that looked only at the disk let six downloads start at once onto a drive
# with room for two: each one, on its own, fitted.
_reservations: Dict["DownloadTask", int] = {}

# The task writing each image. A second writer on one .part interleaves two
# downloads into it, so there is only ever one, whichever view started it.
_writing: Dict[str, "DownloadTask"] = {}


def _read_ahead(pieces: Iterator[bytes], check: Callable[[], None]) -> Iterator[bytes]:
    """`pieces`, taken in on a thread of their own while the caller is busy
    writing, in blocks of up to BLOCK_BYTES. What ends them is raised here after
    the last of what came before it. `check` is called while there is nothing."""
    waiting: deque = deque()
    changed = threading.Condition()
    held, over, unwanted = 0, False, False
    error: Optional[BaseException] = None

    def take_in():
        nonlocal held, over, error
        try:
            for piece in pieces:
                with changed:
                    waiting.append(piece)
                    held += len(piece)
                    changed.notify_all()
                    while held >= READ_AHEAD_BYTES and not unwanted:
                        changed.wait()
                    if unwanted:
                        break
        except BaseException as e:
            error = e
        finally:
            close = getattr(pieces, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    close()
            with changed:
                over = True
                changed.notify_all()

    thread = threading.Thread(target=take_in, name="read-ahead", daemon=True)
    thread.start()
    try:
        while True:
            check()
            block, size = [], 0
            with changed:
                if not waiting and not over:
                    changed.wait(0.2)
                while waiting and size < BLOCK_BYTES:
                    block.append(waiting.popleft())
                    size += len(block[-1])
                held -= size
                ended = over and not waiting and not block
                changed.notify_all()
            if block:
                yield block[0] if len(block) == 1 else b"".join(block)
            elif ended:
                if error is not None:
                    raise error
                return
    finally:
        with changed:
            unwanted = True
            changed.notify_all()
        # A read from a silent server ends with its timeout, as ever.
        thread.join()


class _HeldBack:
    """A file open for writing that gets nothing before flush(). Many systems
    write straight through to a stick, and it should have its turn first; see
    _DriveTurns. It then gets pieces of BLOCK_BYTES: given 30 MB at once, a
    stick can take seconds longer over them."""

    def __init__(self, raw):
        self._raw, self._held, self._size = raw, [], 0
        self.name, self.fileno = raw.name, raw.fileno
        self._at = 0

    def write(self, data: bytes) -> int:
        self._held.append(data)
        self._size += len(data)
        return len(data)

    def tell(self) -> int:
        return self._at + self._size

    def seek(self, at: int) -> int:
        self.flush()
        self._at = self._raw.seek(at)
        return self._at

    def truncate(self, size: int) -> int:
        self.flush()
        return self._raw.truncate(size)

    def read(self, size: int = -1) -> bytes:
        self.flush()
        data = b""
        while size < 0 or len(data) < size:
            more = self._raw.read(size - len(data) if size >= 0 else BLOCK_BYTES)
            if not more:
                break
            data += more
        self._at += len(data)
        return data

    def flush(self) -> None:
        data = memoryview(b"".join(self._held))
        self._held, self._size, done = [], 0, 0
        while done < len(data):
            until = done + BLOCK_BYTES - self._at % BLOCK_BYTES
            wrote = self._raw.write(data[done:until])
            done += wrote
            self._at += wrote

    def close(self, write: bool = True) -> None:
        try:
            if write:
                self.flush()
        finally:
            self._raw.close()


class _DriveTurns:
    """Whose turn it is to have a drive write out what it was given. Several at
    once take as long as one after the other, and leave no gap for the window.
    That has things to ask and to write as well, and stands still until it is
    through: a flush does not begin while it does."""

    def __init__(self):
        self._turns: Dict[Optional[int], threading.Lock] = {}
        self._first: Dict[Optional[int], int] = {}      # how many go first
        self._changed = threading.Condition()
        # Whether the window stands still now. Set by ui/stall_watch.py.
        self.window_waits: Callable[[], bool] = lambda: False

    @contextlib.contextmanager
    def flush(self, device: Optional[int]):
        with self._changed:
            turn = self._turns.setdefault(device, threading.Lock())
        with turn:
            # Not for ever: a question may have come up in between.
            until = time.monotonic() + GIVE_WAY_SECONDS
            with self._changed:
                while self._first.get(device) and (left := until - time.monotonic()) > 0:
                    self._changed.wait(left)
            while self.window_waits() and time.monotonic() < until:
                time.sleep(0.005)
            yield

    @contextlib.contextmanager
    def first(self, device: Optional[int]):
        """No flush begins while this lasts. One under way goes on."""
        with self._changed:
            self._first[device] = self._first.get(device, 0) + 1
        try:
            yield
        finally:
            with self._changed:
                self._first[device] -= 1
                self._changed.notify_all()


_turns = _DriveTurns()


def going_first(task: Optional["DownloadTask"]):
    """For the UI thread: a block of small reads and writes to the drive `task`
    writes to, between two flushes of the downloads."""
    return _turns.first(task.device) if task is not None else contextlib.nullcontext()


def _next_flush(size: int, seconds: float) -> int:
    """After how many bytes to flush again, when `size` took `seconds`."""
    fits = int(size * FLUSH_SECONDS / seconds) if seconds > 0 else FLUSH_EVERY_BYTES
    # Half of the most, since the sidecar may be behind by the other half.
    return min(max(fits, SMALLEST_FLUSH_BYTES), max(FLUSH_EVERY_BYTES // 2, 1))


def _device(folder: str) -> Optional[int]:
    """Which disk `folder` is on, or would be. None when that cannot be told."""
    while folder:
        try:
            return os.stat(folder).st_dev
        except OSError:
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
    return None


def reserved_bytes(except_task=None, folder: str = "", device: Optional[int] = None) -> int:
    """What the transfers in flight are still going to write; with `folder`,
    to the disk that is on, or to `device`. A Windows image is made on this
    computer first."""
    device = _device(folder) if folder else device
    with _lock:
        return sum(n for t, n in _reservations.items() if t is not except_task
                   and (None in (device, t.device) or t.device == device))


def reserve(task: "DownloadTask", n_bytes: int) -> None:
    """Claim room for `task`, also ahead of its start. cancel() or stop()
    gives it back, and so does the end of the transfer."""
    with _lock:
        # A cancelled transfer gave its room back already; its thread may
        # still be on the way out.
        if not task.halted:
            _reservations[task] = max(n_bytes, 0)


def _path_key(path: str) -> str:
    """One name for one file. Case is dropped because sticks ignore it."""
    return os.path.realpath(path).casefold()


def _process_lock(key: str) -> Optional[QLockFile]:
    """The lock that keeps a second VEIM process off the same image. It lives
    in the per-user folder: a drive may be read-only, full or gone. None when
    that folder cannot be written to, which is no reason to refuse a download."""
    name = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:24]
    try:
        lock = QLockFile(paths.state_path(f"transfer-{name}.lock"))
    except OSError as e:
        log.warning(f"No lock against a second VEIM process: {e}")
        return None
    # Never stale by age, since a transfer can take hours. One left by a
    # process that is gone is recognised by its process id.
    lock.setStaleLockTime(0)
    return lock


def _headers_for(url: str) -> dict:
    ua = ("curl/8.4.0" if ("sourceforge" in url or "ibiblio" in url)
          else "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
    # Uncompressed: a compressed reply states the compressed size, and the
    # percentage, the space check and every resume offset are then wrong.
    return {"User-Agent": ua, "Accept": "*/*", "Accept-Encoding": "identity"}


def probe_size(url: str, session: Optional[requests.Session] = None) -> int:
    """How many bytes a download is, or 0 when the server will not say.

    Asked before a transfer starts, so that one which will not fit can be
    refused - or the room made for it - before anything is written. A HEAD
    first; a mirror that refuses those gets a GET that is closed unread.
    """
    session = session or requests.Session()
    headers = _headers_for(url)
    try:
        resp = session.head(url, headers=headers, timeout=(20, 30), allow_redirects=True)
        length = resp.headers.get("Content-Length") if resp.ok else None
        resp.close()
        if not length:
            resp = session.get(url, headers=headers, stream=True, timeout=(20, 30),
                               allow_redirects=True)
            length = resp.headers.get("Content-Length") if resp.ok else None
            resp.close()
        return int(length) if length else 0
    except (requests.exceptions.RequestException, ValueError) as e:
        log.warning(f"Could not learn the size of {url}: {e}")
        return 0


def free_for_download(dest_dir: str) -> int:
    """Free space on the drive, less what running transfers still need."""
    total, used, free = shutil.disk_usage(dest_dir)
    return free - reserved_bytes(folder=dest_dir)


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.2f} GB"


def too_large_for(folder: str, n_bytes: int) -> str:
    """Why a file of this size cannot be stored in `folder`, or ""."""
    limit = max_file_size(folder)
    if limit is None or n_bytes <= limit:
        return ""
    return (f"This drive is formatted as FAT32, which cannot hold a file of 4 GB or more, "
            f"and this one is {_gb(n_bytes)}. Reformatting the Ventoy partition as exFAT "
            f"solves that, but erases it.")


class DownloadError(Exception):
    """A transfer ended, and the message says why in words for the user."""


class InsufficientSpaceError(DownloadError):
    pass


class FileTooLargeError(DownloadError):
    """The drive's filesystem cannot hold a file of this size."""


class ChecksumError(DownloadError):
    """The finished file did not match the checksum it should have."""


class ArchiveError(DownloadError):
    """The download was an archive we could not turn into a bootable ISO."""


class NotAnImageError(DownloadError):
    """The server sent something else than the image."""


class DriveError(DownloadError):
    """The drive refused a read or a write."""


class PathInUseError(DownloadError):
    """Another transfer is writing the same image."""


class _TransferCutShort(DownloadError):
    """Fewer bytes than announced arrived. Retried like any lost connection."""


class _NotTheSameFile(DownloadError):
    """The server cannot be asked again for the file that is here."""


class _Halted(Exception):
    """cancel() or stop() was called."""


# What an error's text looks like when a library, not a person, wrote it.
_RAW_TEXT = re.compile(r"HTTPS?Connection|\bMax retries exceeded|\burllib3|object at 0x|"
                       r"\('Connection |\bRemoteDisconnected|\[Errno |\[WinError |\[SSL|"
                       r"\bSSLError|\b\d{3} (?:Client|Server) Error|NameResolution|"
                       r"\bRead timed out|\bExpecting value: line")
_OFFLINE_TEXT = re.compile(r"NewConnectionError|NameResolution|Failed to resolve|getaddrinfo|"
                           r"timed out|Connection aborted|Connection refused|Connection reset|"
                           r"RemoteDisconnected|unreachable|[Nn]o route to host|"
                           r"ConnectTimeout|ReadTimeout|Connection broken")
_CERTIFICATE_TEXT = re.compile(r"CERTIFICATE_VERIFY_FAILED|certificate verify failed|"
                               r"SSLCertVerificationError")
_STATUS_TEXT = re.compile(r"\b(\d{3}) (?:Client|Server) Error|too many (\d{3}) error responses")

# The advice for whatever a missing connection may explain.
CHECK_CONNECTION = "Check your connection."
# Read while it is away, and on the row that is there when it is back.
DISCONNECTED = "The drive was disconnected. Try again once it is back."

# When not even a little of it gets through intact.
DAMAGED = ("What arrives is damaged each time, on the way here. Try again later, or on another "
           "network.")

# Windows' ways to say that a drive is no longer there, and POSIX's.
_GONE_WINERRORS = {21, 433, 1006, 1167}
_GONE_ERRNOS = {errno.ENODEV, errno.ENXIO}


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """`exc` and every exception it wraps. requests and urllib3 pass the inner
    one as an argument or a `reason` more often than as the cause."""
    seen, queue = set(), [exc]
    while queue:
        e = queue.pop(0)
        if id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        inner = [e.__cause__, e.__context__, getattr(e, "reason", None), *e.args]
        queue += [i for i in inner if isinstance(i, BaseException)]


def _is_certificate_error(exc: BaseException) -> bool:
    return any(_CERTIFICATE_TEXT.search(f"{type(e).__name__} {e}") for e in _chain(exc))


def _is_timeout(exc: BaseException) -> bool:
    """Whether something answered too slowly, as opposed to not at all."""
    kinds = (requests.exceptions.Timeout, urllib3.exceptions.TimeoutError, TimeoutError)
    # urllib3 derives a failed lookup and a refused connection from its
    # timeout. When a timeout was behind one, that is further down the chain.
    other = urllib3.exceptions.NewConnectionError
    return any((isinstance(e, kinds) and not isinstance(e, other)) or "timed out" in str(e)
               for e in _chain(exc))


def is_offline_error(exc: BaseException) -> bool:
    """Whether the network, rather than an answer from it, was the problem.

    Read from the text as well: a recipe that could not reach its page puts
    the error it caught into a sentence of its own.
    """
    if _is_certificate_error(exc):
        return False            # something answered, and was not trusted
    kinds = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
             urllib3.exceptions.NewConnectionError, urllib3.exceptions.TimeoutError,
             ConnectionError, TimeoutError)
    return any((isinstance(e, kinds) and not isinstance(e, requests.exceptions.SSLError))
               or type(e).__name__ == "gaierror" or _OFFLINE_TEXT.search(str(e))
               for e in _chain(exc))


def _in_brief(exc: BaseException) -> str:
    """A few words for a network error, to stand in for its text."""
    if _is_certificate_error(exc):
        return "its security certificate could not be verified"
    for e in _chain(exc):
        status = getattr(getattr(e, "response", None), "status_code", None)
        match = _STATUS_TEXT.search(str(e))
        if status or match:
            return f"HTTP {status or match.group(1) or match.group(2)}"
    if _is_timeout(exc):
        return "it stopped responding"
    return "no connection" if is_offline_error(exc) else "it gave no usable answer"


def _describe_scrape_error(exc: ScrapeError) -> str:
    """The recipe's own reason, with any library text in it put into words."""
    reason = str(exc.reason)
    for inner in _chain(exc):
        text = str(inner)
        if (not isinstance(inner, ScrapeError) and text and text in reason
                and (_RAW_TEXT.search(text)
                     or isinstance(inner, requests.exceptions.ConnectionError))):
            reason = reason.replace(text, _in_brief(inner))
            break
    raw = _RAW_TEXT.search(reason)
    if raw:
        # Caught further away, or shortened by the recipe: from here on it is
        # the library's text.
        start = reason[:raw.start()].rstrip(" (:-,'\"")
        reason = f"{start} ({_in_brief(Exception(reason[raw.start():]))})".strip()
    if is_offline_error(exc):
        return f"{reason[:1].upper()}{reason[1:]}. {CHECK_CONNECTION}"
    return f"Couldn't find a current release - {reason}"


def _is_gone(exc: OSError, folder: str = "") -> bool:
    """Whether a failed read or write means that the drive was taken away."""
    if getattr(exc, "winerror", None) in _GONE_WINERRORS or exc.errno in _GONE_ERRNOS:
        return True
    if folder:
        return not os.path.isdir(folder)
    # No folder to look for: a missing drive letter still shows in the path.
    anchor = os.path.splitdrive(str(exc.filename or ""))[0]
    return bool(anchor) and not os.path.exists(anchor + os.sep)


def _host_of(url: str) -> str:
    try:
        return urlparse(url).netloc or ""
    except ValueError:
        return ""


def describe_failure(exc: Exception, url: str = "") -> str:
    """A sentence a person can act on, instead of a requests traceback.

    The UI shows whatever comes back from a failed transfer, and the raw
    exception is a 300-character urllib3 dump naming a pool class and a C
    source line. The detail still reaches the log; this is what reaches the
    user.
    """
    if isinstance(exc, DownloadError):
        return str(exc)
    if isinstance(exc, ScrapeError):
        return _describe_scrape_error(exc)

    host = _host_of(getattr(getattr(exc, "request", None), "url", "") or "") or _host_of(url)
    where = f" ({host})" if host else ""

    if _is_certificate_error(exc):
        # Not blamed on the mirror alone: a wrong clock, and a network or an
        # antivirus that inspects HTTPS, fail in exactly this way.
        return (f"The security certificate of {host or 'the mirror'} could not be verified. "
                f"Check this computer's date, and whether your network or antivirus "
                f"inspects HTTPS. If neither, try again later.")
    if isinstance(exc, requests.exceptions.SSLError):
        return f"The secure connection to the mirror{where} failed. Try again later."
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return f"The mirror{where} redirected in a loop."
    if isinstance(exc, requests.exceptions.HTTPError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):
            return f"The mirror{where} no longer has this file."
        if status in (401, 403):
            return f"The mirror{where} refused the download."
        if status == 429:
            return f"The mirror{where} is busy (HTTP 429). Try again later."
        if status and 500 <= status < 600:
            return f"The mirror{where} is having trouble (HTTP {status})."
        return f"The mirror{where} returned HTTP {status}." if status else \
            f"The mirror{where} rejected the download."
    if is_offline_error(exc):
        if _is_timeout(exc):
            return f"The mirror{where} stopped responding."
        return f"Could not reach the mirror{where}. {CHECK_CONNECTION}"
    if isinstance(exc, OSError) and not isinstance(exc, requests.exceptions.RequestException):
        if _is_gone(exc):
            return DISCONNECTED
        reason = getattr(exc, "strerror", None) or str(exc)
        return f"Could not write to the drive: {reason}"

    text = str(exc).strip() or exc.__class__.__name__
    return text if len(text) <= 200 else text[:197] + "..."


def _is_in_use(exc: OSError) -> bool:
    """Whether a file could not be opened or replaced because a program has
    it open, which passes. Being refused access is about permissions, except
    that Windows says the same when the file to be replaced is open."""
    code = getattr(exc, "winerror", None)
    return (code in (32, 33) or (code == 5 and exc.filename2 is not None)
            or exc.errno in (errno.EBUSY, errno.ETXTBSY))


# The C library behind open() on Windows.
_crt = ctypes.CDLL("ucrtbase") if os.name == "nt" else None


def _open(path: str, mode: str, buffering: int = -1):
    """open(), with the reason Windows gave when it fails. Python passes on
    only what the C library makes of it, which is "Permission denied" for a
    file in use and for a write-protected drive alike."""
    if _crt is None:
        return open(path, mode, buffering=buffering)
    _crt._set_doserrno(0)
    try:
        return open(path, mode, buffering=buffering)
    except OSError as e:
        code = ctypes.c_ulong()
        if _crt._get_doserrno(ctypes.byref(code)) or not code.value or e.winerror:
            raise
        raise OSError(e.errno, e.strerror, e.filename, code.value) from e


def flush_to_drive(f) -> None:
    """Return once the drive has what was written to `f`, not the cache."""
    f.flush()
    try:
        if sys.platform == "darwin":
            import fcntl
            try:
                # fsync() on macOS stops at the drive's own cache.
                fcntl.fcntl(f.fileno(), fcntl.F_FULLFSYNC)
                return
            except OSError:
                pass            # not offered by every filesystem
        os.fsync(f.fileno())
    except OSError as e:
        # A filesystem that cannot flush has not failed to.
        if e.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise


def _flush_folder(folder: str) -> None:
    """Make a rename last. Windows has no such call, and needs none."""
    if os.name != "posix":
        return
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _read_past_cache(fh) -> None:
    """Ask for the drive's copy: what was just written is still in memory, and
    comparing that proves nothing about the stick."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        if sys.platform == "darwin":
            import fcntl
            fcntl.fcntl(fh.fileno(), fcntl.F_NOCACHE, 1)
        else:
            os.posix_fadvise(fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def sha256_of(path: str, chunk_size: int = BLOCK_BYTES,
              on_block: Optional[Callable[[int], None]] = None) -> str:
    """Stream a file through SHA-256.

    ISOs run to several GB, so this reads in chunks rather than loading the
    file into memory. `on_block` is told how many bytes have been read after
    each one; whatever it raises ends the reading.
    """
    digest = hashlib.sha256()
    read = 0
    with _open(path, "rb") as fh:
        _read_past_cache(fh)
        for block in iter(lambda: fh.read(chunk_size), b""):
            digest.update(block)
            read += len(block)
            if on_block:
                on_block(read)
    return digest.hexdigest()


def looks_like_iso(path: str) -> bool:
    """Whether a file has the volume descriptors of an ISO9660 or UDF image,
    which start at sector 16. An error page saved as .iso does not."""
    with _open(path, "rb") as fh:
        fh.seek(16 * 2048)
        descriptors = fh.read(16 * 2048)
    return any(descriptors[at + 1:at + 6] in (b"CD001", b"NSR02", b"NSR03")
               for at in range(0, len(descriptors), 2048))


def _image_in(archive: zipfile.ZipFile) -> zipfile.ZipInfo:
    members = [m for m in archive.infolist() if not m.is_dir() and is_bootable(m.filename)]
    if len(members) != 1:
        raise ArchiveError(
            f"expected exactly one bootable image inside the archive, found {len(members)}")
    return members[0]


def extract_iso_from_zip(zip_path: str, dest_path: str,
                         on_block: Optional[Callable[[int], None]] = None,
                         choose: Callable[[zipfile.ZipFile], zipfile.ZipInfo] = _image_in) -> str:
    """Unpack the single bootable image inside `zip_path` to `dest_path`, and
    return its SHA-256.

    Some projects publish only a zipped image - Memtest86+ ships
    mt86plus_<ver>_x86_64.iso.zip and no plain .iso at all. Ventoy boots the
    image, not the archive, so writing the archive to the drive would leave
    the user with something that silently never appears in the boot menu.
    """
    digest = hashlib.sha256()
    written = unflushed = 0
    with _open(zip_path, "rb") as packed, zipfile.ZipFile(packed) as archive:
        with archive.open(choose(archive)) as src, _open(dest_path, "wb") as out:
            device, flush_at = _device(os.path.dirname(dest_path)), FIRST_FLUSH_BYTES

            def flush() -> float:
                with _turns.flush(device):
                    began = time.monotonic()
                    flush_to_drive(out)
                    return time.monotonic() - began
            for block in iter(lambda: src.read(BLOCK_BYTES), b""):
                out.write(block)
                digest.update(block)
                written += len(block)
                unflushed += len(block)
                if unflushed >= flush_at:
                    flush_at, unflushed = _next_flush(unflushed, flush()), 0
                if on_block:
                    on_block(written)
            flush()
    return digest.hexdigest()


class RateMeter:
    """How fast a transfer gets on, and how long the rest will take.

    A transfer runs in cycles: megabytes arrive in a moment, then nothing does
    for the seconds in which they are written out to the drive. Whatever looks
    at the last few seconds sees one half of that, a speed near zero or that of
    the network alone, and a time left that is hours off either way. So the two
    are measured apart: the time a byte takes to arrive, and the time it takes
    to get onto the drive. Their sum is what every byte still to come will take.

    Arrivals are averaged with a weight that fades with age. Unlike a window
    that slides, this does not forget all it knew after a silence.
    """

    def __init__(self, memory: float = SPEED_MEMORY_SECONDS):
        self.memory = memory
        # (seconds, bytes) of what was written out last. They outlive a
        # reset(): another connection writes to the same drive.
        self._flushes: deque = deque(maxlen=8)
        self.reset()

    def reset(self) -> None:
        """Start afresh - after a retry, the old connection says nothing."""
        self._at: Optional[float] = None        # set by the first bytes
        self._count = 0
        self._seconds = self._bytes = 0.0       # faded with age
        self._measured = 0.0                    # seconds, not faded
        self._writing = 0.0                     # seconds since the last flush

    def update(self, downloaded_bytes: int) -> None:
        """Bytes have arrived. The first ones start the clock: how long the
        mirror took to answer is not how long it takes to send."""
        now = time.monotonic()
        if self._at is not None:
            # As long as little is known, one silence must not outweigh it.
            elapsed = min(now - self._at, SILENCE_SECONDS, max(0.5, self._seconds))
            fade = math.exp(-elapsed / self.memory)
            self._seconds = self._seconds * fade + elapsed
            self._bytes = self._bytes * fade + downloaded_bytes - self._count
            self._measured += min(elapsed, 0.5)
        self._at, self._count = now, downloaded_bytes

    def wrote(self, seconds: float) -> None:
        """Handing the bytes to the system took `seconds`, until now. Some
        systems let the drive hold up this, and others the flush."""
        self._writing += seconds
        self._at = time.monotonic()

    def flushed(self, seconds: float, size: int) -> None:
        """`size` bytes took `seconds` more to be written out, until now."""
        self._flushes.append((self._writing + seconds, size))
        self._writing = 0.0
        self._at = time.monotonic()

    @property
    def _drive_per_byte(self) -> float:
        kept = list(self._flushes)
        if not kept:
            return 0.0
        if len(kept) >= 4:
            # One that hung for a minute is no measure of the others.
            most = 3 * statistics.median_low(seconds / size for seconds, size in kept)
            kept = [(min(seconds, most * size), size) for seconds, size in kept]
        return sum(seconds for seconds, _ in kept) / sum(size for _, size in kept)

    @property
    def pace(self) -> Optional[Tuple[float, float]]:
        """The seconds a byte takes to arrive and to get onto the drive, or
        None while they cannot be told."""
        needed = ETA_AFTER_SECONDS if self._flushes else ETA_WITHOUT_FLUSH_SECONDS
        known = self._measured + sum(seconds for seconds, _ in self._flushes)
        if known < needed or self._seconds <= 0 or self._bytes <= 0:
            return None
        return self._seconds / self._bytes, self._drive_per_byte

    @property
    def speed_mbps(self) -> float:
        if self._seconds <= 0 or self._bytes <= 0:
            return 0.0
        return 1 / (self._seconds / self._bytes + self._drive_per_byte) / (1024 * 1024)

    def eta_seconds(self, remaining_bytes: int, unwritten: int = 0) -> int:
        """Seconds the rest will take, or 0 when that cannot be known yet.
        `unwritten` bytes have arrived but are not written out."""
        if self.pace is None:
            return 0
        arriving, writing = self.pace
        return max(0, int(remaining_bytes * (arriving + writing) + unwritten * writing))


# The fields of DownloadTask.about that the sidecar records.
ABOUT_FIELDS = ("key", "flavor_id", "display_name", "version")
# One more: the filename of the ISO the download is to take the place of, ""
# for none. Whoever goes on with it later must not take another one for that.
REPLACES = "replaces"


def read_meta(path: str) -> Optional[dict]:
    """A sidecar with every field present, or None when there is none that
    can be read."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    def number(name: str, default: int) -> int:
        value = data.get(name)
        return value if type(value) is int and value >= 0 else default

    fields = ("url", "final_url", "sha256", "etag", "last_modified") + ABOUT_FIELDS
    replaces = data.get(REPLACES)
    return {**{name: str(data.get(name) or "") for name in fields},
            # None when it does not say.
            REPLACES: replaces if isinstance(replaces, str) else None,
            "total": number("total", 0),
            # Everything, when it does not say.
            "written": number("written", sys.maxsize)}


def _is_being_written(dest_path: str) -> bool:
    """Whether a task here, or another VEIM process, is at work on it."""
    key = _path_key(dest_path)
    with _lock:
        if key in _writing:
            return True
    lock = _process_lock(key)
    if lock is None or not os.path.exists(lock.fileName()):
        return False
    if lock.tryLock(0):         # left by a process that is gone
        lock.unlock()
        return False
    return lock.error() == QLockFile.LockError.LockFailedError


def discard_files(dest_path: str, owner: Optional["DownloadTask"] = None,
                  infix: str = "") -> str:
    """Delete what a download to `dest_path` left unfinished, or a copy with
    COPY_INFIX, unless a task other than `owner` is at work on it. Returns ""
    or what went wrong."""
    # Not while holding the lock: it asks the drive, and everybody needs that.
    key = owner._key if owner is not None and owner._key else _path_key(dest_path)
    with _lock:
        if _writing.get(key) not in (None, owner):
            return f"{os.path.basename(dest_path)} is being downloaded."
    error = ""
    # The sidecar last, so that a .part that stays can still be named.
    for suffix in (PART_SUFFIX, META_SUFFIX + ".tmp", META_SUFFIX):
        path = dest_path + infix + suffix
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            error = error or f"Could not delete {os.path.basename(path)}: {e.strerror or e}"
            if suffix == PART_SUFFIX:
                break
    return error


def usable_bytes(size: int, meta: dict, checked: bool) -> int:
    """How much of a partial file of `size` bytes can be built on. `checked`
    says that a published checksum will tell whether the whole is right.

    Bytes past the last flush may be holes, if the drive was pulled out. But
    more of them than ever go unflushed were added after that by an older
    VEIM, which goes on with the file and leaves the record as it is.
    """
    if checked and size - meta["written"] > FLUSH_EVERY_BYTES + BLOCK_BYTES:
        return size
    return min(size, meta["written"])


class DownloadTask:
    # Whether an unfinished .part is worth keeping.
    _resumes = True
    _infix = ""
    _disconnected = f"{DISCONNECTED} The download goes on from where it stopped."
    _verifying = "Verifying the download"

    def __init__(self, url: str, dest_path: str,
                 session: Optional[requests.Session] = None, sha256: str = "",
                 archive: str = "", about: Optional[dict] = None):
        self.url = url
        self.dest_path = dest_path
        self.part_path = dest_path + self._infix + PART_SUFFIX
        self.meta_path = dest_path + self._infix + META_SUFFIX
        # Whether a file that has the image's name by the time that is there
        # is an old release, or one somebody else has put there.
        self.overwrites = True
        # Published checksum, verified before .part is promoted to .iso.
        self.sha256 = (sha256 or "").strip().lower()
        # "zip" when the fetched file is an archive to unpack, "" for a raw ISO.
        self.archive = (archive or "").strip().lower()
        self.session = session or requests.Session()
        # Which release this is, so that a partial file can be named later:
        # key, flavor_id, display_name, version, and what it replaces.
        self.about = dict(about or {})

        self.is_cancelled = False
        self.is_stopped = False
        # Set when the thread has ended and the path is free again.
        self.done = threading.Event()
        # What the row shows in place of the speed while no bytes arrive:
        # "Connection lost, retrying in 5 s (2 of 4)".
        self.note = ""
        # "" while bytes arrive, then "flushing", "verifying" or "unpacking".
        self.phase = ""
        self.phase_fraction: Optional[float] = None
        # For a transfer of several steps, each with bytes or a phase of its
        # own: which one this is, what is done in it, and how much of all of
        # them is done. That goes up once, instead of once for each step.
        self.step = ""
        self.doing = ""
        self.overall: Optional[float] = None
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.speed_mbps = 0.0
        self.eta_seconds = 0
        # As RateMeter.pace, for an estimate of several downloads.
        self.pace: Optional[Tuple[float, float]] = None
        # SHA-256 of the image on the drive, once it is there. For an archive
        # this is the unpacked image, not the file that was downloaded.
        self.digest = ""

        self._folder = os.path.dirname(os.path.abspath(dest_path))
        self.device = _device(self._folder)
        # Gone means that the drive is. The image's folder may not exist yet.
        self._landmark = os.path.dirname(self._folder)
        self._meter = RateMeter()
        self._progress_cb: Optional[Callable[["DownloadTask"], None]] = None
        self._last_report = 0.0
        self._key = ""                  # this task's entry in _writing
        self._process_lock: Optional[QLockFile] = None
        self._owns_files = False        # .part is this task's to write and delete
        self._opened_part = False       # and it has done so
        self._refused = False           # another task was at work on the image
        self._running = False           # a thread will look at the flags again
        self._placed = False            # the image has its final name
        self._read_since: Optional[float] = None
        self._answered = False          # this attempt got a response
        self._started_at = 0            # the byte this attempt writes from
        self._resumed = False           # .part holds bytes of an earlier response
        self._meta: Optional[dict] = None       # the sidecar
        # SHA-256 of what this run wrote since it last began at byte 0, and how
        # much that is. It holds for the file only when that is all of it.
        self._hash = None
        self._hashed = 0
        self._recorded = (0, 0.0)       # the last _save_meta(): how much, and when

    # ----------------------------------------------------------- control

    @property
    def can_pause(self) -> bool:
        """Whether stopping keeps what has arrived."""
        return self._resumes

    @property
    def halted(self) -> bool:
        return self.is_cancelled or self.is_stopped

    @property
    def stalled_seconds(self) -> float:
        """How long the server has been silent, 0 while nothing is awaited."""
        since = self._read_since
        return max(0.0, time.monotonic() - since) if since is not None else 0.0

    def cancel(self) -> None:
        """End the transfer and discard the partial file."""
        self._halt("is_cancelled")
        log.info(f"Download cancellation requested for {self.dest_path}")

    def stop(self) -> None:
        """End the transfer and keep the partial file, to resume from later."""
        self._halt("is_stopped")
        log.info(f"Download pause requested for {self.dest_path}")

    def _halt(self, flag: str) -> None:
        """Returns at once. The thread notices between two blocks, or when a
        blocked read times out; the room it had claimed is free from now on."""
        with _lock:
            if self._placed or self.is_cancelled:
                return              # the image is there, or nothing is
            setattr(self, flag, True)
            _reservations.pop(self, None)
            running = self._running
        if self.is_cancelled and not running:
            self._give_up()     # paused or failed earlier, or never started

    def _give_up(self) -> None:
        """Discard the partial file of a cancelled task that is not at work
        on it. A paused one that still is gets the job; one that is active
        has nothing to do with this cancel."""
        if not self._resumes or self._refused:
            return              # what is there is not this task's
        key = self._key or _path_key(self.dest_path)
        with _lock:
            owner = _writing.get(key)
        if owner is not None:
            if owner.halted:
                owner.cancel()
        elif not _is_being_written(self.dest_path):
            error = discard_files(self.dest_path)
            if error:
                log.warning(error)

    def _check_halted(self) -> None:
        if self.halted:
            raise _Halted()

    def start_async(self, progress_callback: Optional[Callable[['DownloadTask'], None]] = None,
                    completion_callback: Optional[Callable[[bool, str], None]] = None):
        """Run on a thread of its own. `completion_callback` is called exactly
        once, whatever happens, and by then the path is free again."""
        self._progress_cb = progress_callback
        self._running = True
        threading.Thread(target=self._run, args=(completion_callback,), daemon=True).start()

    # --------------------------------------------------------- the thread

    def _run(self, completion_cb):
        try:
            self._claim_path()
            self._transfer()
            outcome = (True, "Success")
        except _Halted:
            outcome = (False, "Cancelled by user" if self.is_cancelled else "Paused")
        except DownloadError as e:
            log.error(f"Transfer of {self.dest_path} failed: {e}")
            outcome = (False, str(e))
        except Exception as e:
            log.exception(f"Transfer of {self.dest_path} failed: {e}")
            outcome = (False, describe_failure(e, self.url))
        if not outcome[0]:
            self.digest = ""
        try:
            self._leave_path(success=outcome[0])
        except Exception as e:
            log.exception(f"Could not clean up after {self.dest_path}: {e}")
        try:
            if completion_cb:
                completion_cb(*outcome)
        except Exception as e:
            log.exception(f"The end of {self.dest_path} could not be reported: {e}")
        finally:
            self.done.set()

    def _claim_path(self) -> None:
        """Become the only writer of this image, here and in other processes.

        A task that was halted may sit in a blocked read for a while yet. The
        new attempt waits for it: the user pressed Cancel and then Download,
        and neither is a mistake. One still at work is.
        """
        key = _path_key(self.dest_path)
        waited_for = None
        while True:
            self._check_halted()
            with _lock:
                owner = _writing.get(key)
                if owner is None:
                    _writing[key] = self
                    self._key = key
                    break
            if owner is not waited_for and not owner.halted:
                self._refused = True
                raise PathInUseError("This ISO is already being downloaded.")
            waited_for = owner
            self._report(note="Waiting for the previous attempt to end…")
            owner.done.wait(0.25)

        lock = _process_lock(key)
        if lock is not None:
            if lock.tryLock(0):
                self._process_lock = lock
            elif lock.error() == QLockFile.LockError.LockFailedError:
                self._refused = True
                raise PathInUseError(
                    "This ISO is already being downloaded by another VEIM window.")
            else:
                log.warning(f"Could not take the lock for {self.dest_path}: {lock.error()}")
        self._owns_files = True

    def _leave_path(self, success: bool) -> None:
        """Clean up if need be, and let the next task have the path."""
        discarded = give_up = False
        while True:
            with _lock:
                # A copy starts from zero, so what it wrote is of no use.
                unwanted = self.is_cancelled if self._resumes else self._opened_part
                if discarded or success or not self._owns_files or not unwanted:
                    # In one step: a cancel() either comes before this and is
                    # seen above, or after it and cleans up by itself.
                    if self._process_lock is not None:
                        self._process_lock.unlock()
                    self._running = False
                    give_up = self.is_cancelled and not self._owns_files
                    _reservations.pop(self, None)
                    if self._key:
                        _writing.pop(self._key, None)
                    break
            self._discard()
            discarded = True
        if give_up:
            self._give_up()

    def _transfer(self) -> None:
        self._check_folder()
        started_over = False
        while True:
            self._receive()
            self._check_halted()
            try:
                self._verify_or_repair()
                break
            except ChecksumError:
                # Whatever is wrong with these bytes, resuming keeps it.
                self._discard()
                if not self._resumed or started_over:
                    raise
                # Part of it came from an earlier attempt, perhaps from
                # another release under the same name. That is not the
                # user's to sort out, so it is fetched once more, whole.
                log.warning(f"The resumed {os.path.basename(self.dest_path)} does not match "
                            f"its checksum; starting over")
                started_over, self._resumed = True, False
                self._report(note="The resumed file was damaged, starting over…")
        self._place()
        self._report()

    def _check_folder(self) -> None:
        # Only the folder itself is created: with the drive gone, creating
        # its parents would put the ISO on whatever disk is under the path.
        with self._on_drive():
            try:
                os.mkdir(self._folder)
            except OSError:
                # There, perhaps only just: two downloads start together.
                if not os.path.isdir(self._folder):
                    raise
        self._landmark = self._folder

    # --------------------------------------------------------- reporting

    def _report(self, note: str = "", phase: str = "", fraction: Optional[float] = None) -> None:
        """Say what is happening now. Without arguments: bytes are arriving."""
        self.note, self.phase, self.phase_fraction = note, phase, fraction
        if note or phase:
            self.speed_mbps = 0.0
            self.eta_seconds = 0
            self.pace = None
        self._last_report = time.monotonic()
        if self._progress_cb and not self.halted:
            try:
                self._progress_cb(self)
            except Exception as e:
                # The view may be gone. The download is not to blame.
                log.debug(f"Progress of {self.dest_path} could not be reported: {e}")

    def _phase_steps(self, note: str, phase: str, size: int) -> Callable[[int], None]:
        """Report a phase, and return what to call after each block of it."""
        self._report(note, phase, 0.0)

        def step(done: int) -> None:
            self._check_halted()
            if time.monotonic() - self._last_report >= PROGRESS_INTERVAL_SECONDS:
                self._report(note, phase, min(done / size, 1.0) if size else None)
        return step

    # --------------------------------------------------------- the drive

    @contextlib.contextmanager
    def _on_drive(self, doing: str = "write to"):
        """Everything that touches the drive goes through here, which is what
        keeps a drive that fails from being taken for a lost connection."""
        try:
            yield
        except OSError as e:
            raise self._drive_error(e, doing) from e

    def _drive_error(self, exc: OSError, doing: str = "write to") -> DownloadError:
        log.warning(f"Could not {doing} the drive for {self.dest_path}: {exc!r}")
        if _is_gone(exc, self._landmark):
            return DriveError(self._disconnected)
        if exc.errno in (errno.ENOSPC, errno.EFBIG, errno.EINVAL):
            # Some systems call a file that got too large for FAT32 a full drive.
            limit = max_file_size(self._folder)
            size = max(self.total_bytes, self.downloaded_bytes + CHUNK_BYTES)
            if limit is not None and size > limit:
                return FileTooLargeError(too_large_for(self._folder, size))
        if exc.errno == errno.ENOSPC:
            with contextlib.suppress(OSError):
                free = shutil.disk_usage(self._folder)[2]
                if free > FLUSH_EVERY_BYTES:
                    return DriveError(f"The drive takes no more data, although it reports "
                                      f"{_gb(free)} free. It may be damaged.")
            return InsufficientSpaceError("The drive is full. Free some space and try again.")
        if exc.errno == errno.EROFS or getattr(exc, "winerror", None) == 19:
            return DriveError("The drive is write-protected.")
        if exc.errno == errno.EBADF:
            # How Windows' C library reports any flush that failed.
            return DriveError(f"Could not {doing} the drive.")
        return DriveError(f"Could not {doing} the drive: {exc.strerror or exc}")

    def _when_free(self, action: Callable[[], T], doing: str = "write to",
                   in_use: str = "The partial download is in use by another program. "
                                 "Close it and try again.") -> T:
        """Do something to a file another program may have open. Antivirus
        lets go within seconds; an emulator has to be closed by the user."""
        deadline = time.monotonic() + IN_USE_PATIENCE_SECONDS
        while True:
            self._check_halted()
            try:
                return action()
            except OSError as e:
                if not _is_in_use(e):
                    raise self._drive_error(e, doing) from e
                if time.monotonic() >= deadline:
                    log.warning(f"Gave up waiting for {self.dest_path}: {e!r}")
                    raise DriveError(in_use) from e
            self._report("Waiting for another program to close the file…", self.phase)
            time.sleep(0.25)

    def _size_on_drive(self) -> int:
        try:
            return os.path.getsize(self.part_path)
        except FileNotFoundError:
            return 0
        except OSError as e:
            raise self._drive_error(e, "read from") from e

    def _check_space(self, size: int, offset: int = 0, on_drive: int = 0) -> None:
        """Raise unless a file of `size` bytes, of which `offset` are written
        already, fits beside the transfers already running. A size of 0 is an
        unknown one.

        Their .part files have taken their bytes off the disk already; what
        they have still to write has not, so it is counted here. `on_drive` is
        how large this file is now: what it has beyond `offset` is about to
        be overwritten, so that room is this transfer's to use.
        """
        too_large = too_large_for(self._folder, size)
        if too_large:
            raise FileTooLargeError(too_large)
        with self._on_drive("read from"):
            free = shutil.disk_usage(self._folder)[2] + max(on_drive - offset, 0)
        remaining = size - offset if size > 0 else 1024 ** 3
        others = reserved_bytes(except_task=self, folder=self._folder)
        if free - others < remaining:
            spoken_for = (f", of which {_gb(others)} is spoken for by downloads already running"
                          if others else "")
            raise InsufficientSpaceError(f"Not enough space on the drive: {_gb(remaining)} "
                                         f"needed, {_gb(free)} free{spoken_for}.")
        reserve(self, remaining)

    def _discard(self) -> None:
        error = discard_files(self.dest_path, owner=self, infix=self._infix)
        if error:
            log.warning(error)
        self._meta = None

    # ------------------------------------------------------- the sidecar

    def _save_meta(self, written: int) -> None:
        """Record what .part is, and how much of it is known to be on the
        drive. A failure costs the next attempt its head start, no more."""
        if self._meta is None:
            return
        self._meta["written"] = written
        scratch = self.meta_path + ".tmp"
        try:
            with open(scratch, "w", encoding="utf-8") as f:
                json.dump(self._meta, f)
                flush_to_drive(f)
            os.replace(scratch, self.meta_path)
        except OSError as e:
            log.warning(f"Could not write {self.meta_path}: {e}")

    # --------------------------------------------------------- the bytes

    def _resume_offset(self) -> int:
        """How much of .part, as it is on the drive now, to build on.

        Never the counter of the attempt before: a stick that lost contact
        for a moment can come back with less than was written to it.
        """
        size = self._size_on_drive()
        if not size:
            return 0
        if self._meta is None:
            self._meta = read_meta(self.meta_path)
        meta = self._meta
        if meta is None:
            # Left by a VEIM that recorded nothing. Only a published checksum
            # can tell whether these bytes belong to this release.
            return size if self.sha256 else 0
        same_release = False
        if self.sha256 and meta["sha256"]:
            if self.sha256 != meta["sha256"]:
                return 0
        elif meta["version"] and self.about.get("version"):
            same_release = meta["version"] == str(self.about["version"])
            if not same_release:
                return 0
        usable = usable_bytes(size, meta, bool(self.sha256))
        if not usable:
            return 0
        complete = usable == meta["total"]
        if self.sha256 or (complete and same_release):
            return usable
        if not (meta["etag"] or meta["last_modified"]):
            return 0            # nothing to recognise the rest of the file by
        # A complete file may still be the release before this one. Asking for
        # its last byte again makes the server name the file it has now.
        return usable - 1 if complete else usable

    def _receive(self) -> None:
        """Return once every byte is in .part, flushed.

        Only what the network does wrong is retried here. A drive that fails
        ends the transfer: trying again cannot help it, and downloading again
        certainly does not.
        """
        retries = missing = setbacks = 0
        had_some = False
        while True:
            self._check_halted()
            offset = self._resume_offset()
            self.downloaded_bytes = self._started_at = offset
            had_some = had_some or offset > 0
            if offset and self._meta and offset == self._meta["total"]:
                self._already_complete(offset)
                return
            self._answered = False
            try:
                log.info(f"Downloading {self.url} (offset {offset})")
                self._fetch(offset)
                return
            except (requests.exceptions.RequestException, _TransferCutShort) as e:
                self._check_halted()
                damaged = self._was_damaged(e)
                if (damaged and self.downloaded_bytes - self._started_at >= SOME_PROGRESS_BYTES
                        and (self._started_at or not had_some)):
                    # Nothing is wrong with the mirror, and what came before
                    # the damage is good. Not worth a wait, or a word.
                    log.info(f"Damaged data at {self.downloaded_bytes}, going on: {e}")
                    retries = missing = 0
                    had_some = True
                    continue
                if self.downloaded_bytes > self._started_at:
                    # The link dropped, but this attempt moved the file on.
                    # Resuming is not a retry; only getting nowhere is.
                    retries = missing = 0
                    if had_some and not self._started_at:
                        # From the start again, though: a mirror that cannot
                        # resume would be asked for the same bytes for ever.
                        setbacks += 1
                    had_some = True
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status == 404:
                    # A redirector may send the next request to a mirror that
                    # does have the file. Worth asking once.
                    missing += 1
                    attempt, allowed = missing, 1
                    delay = RETRY_DELAYS_SECONDS[0]
                else:
                    retries += 1
                    attempt, allowed = retries, len(RETRY_DELAYS_SECONDS)
                    delay = RETRY_DELAYS_SECONDS[min(attempt, allowed) - 1]
                log.warning(f"Download interrupted (attempt {attempt} of {allowed + 1} "
                            f"without progress): {e}")
                if (attempt > allowed or setbacks > len(RETRY_DELAYS_SECONDS)
                        or not self._worth_retrying(e, status)):
                    raise DownloadError(DAMAGED if damaged else
                                        describe_failure(e, self.url)) from e
                self._wait_before_retry(max(delay, self._retry_after(e)), attempt, allowed,
                                        self._what_happened(e, status))

    def _was_damaged(self, exc: Exception) -> bool:
        """Whether HTTPS ended the connection over data that is not what the
        server sent. What it lets through is."""
        return (self._answered and isinstance(exc, requests.exceptions.SSLError)
                and not _is_certificate_error(exc))

    @staticmethod
    def _worth_retrying(exc: Exception, status: Optional[int]) -> bool:
        if status:
            return status in (404, 408, 425, 429) or status >= 500
        if isinstance(exc, _TransferCutShort):
            return True
        # An address that cannot be parsed or loops stays that way, and so
        # does a certificate.
        return not (isinstance(exc, (requests.exceptions.TooManyRedirects, ValueError))
                    or _is_certificate_error(exc))

    def _what_happened(self, exc: Exception, status: Optional[int]) -> str:
        if status == 404:
            return "The mirror did not have the file"
        if status:
            return (f"The mirror is {'having trouble' if status >= 500 else 'busy'} "
                    f"(HTTP {status})")
        if _is_timeout(exc):
            return "The mirror stopped responding"
        if self._was_damaged(exc):
            return "Damaged data was received"
        return "Connection lost" if self._answered else "Could not reach the mirror"

    @staticmethod
    def _retry_after(exc: Exception) -> float:
        """The wait a busy mirror asked for, in seconds or as a date."""
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        value = str(headers.get("Retry-After") or "").strip()
        if value.isdigit():
            seconds = float(value)
        else:
            try:
                seconds = email.utils.parsedate_to_datetime(value).timestamp() - time.time()
            except (TypeError, ValueError, IndexError, OverflowError):
                return 0.0
        return min(max(seconds, 0.0), RETRY_AFTER_LIMIT_SECONDS)

    def _wait_before_retry(self, seconds: float, attempt: int, allowed: int,
                           reason: str) -> None:
        """Pause before the next attempt, telling the row so. Halting ends the
        pause: a Cancel must not be answered by another attempt."""
        deadline = time.monotonic() + seconds
        while True:
            self._check_halted()
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self._report(f"{reason}, retrying in {int(left) + 1} s ({attempt} of {allowed})")
            time.sleep(min(0.5, left))
        self._report(f"Reconnecting ({attempt} of {allowed})…")

    def _request(self, offset: int, end: int = 0):
        """One GET from `offset` on, up to `end` if there is one. Raises for
        anything but an answer."""
        headers = _headers_for(self.url)
        if offset or end:
            headers["Range"] = f"bytes={offset}-{end - 1 if end else ''}"
        self._read_since = time.monotonic()
        try:
            resp = self.session.get(self.url, headers=headers, stream=True, timeout=TIMEOUTS,
                                    allow_redirects=True)
            # Cloudflare curl fallback
            if resp.status_code == 403 and "curl" not in headers["User-Agent"]:
                resp.close()
                headers["User-Agent"] = "curl/8.4.0"
                resp = self.session.get(self.url, headers=headers, stream=True,
                                        timeout=TIMEOUTS, allow_redirects=True)
        except requests.exceptions.RequestException:
            raise
        except (OSError, urllib3.exceptions.HTTPError, http.client.HTTPException) as e:
            raise requests.exceptions.ConnectionError(e) from e
        finally:
            self._read_since = None
        self._answered = True
        return resp

    def try_out(self) -> str:
        """Ask for the image the way the transfer will, and stop at its first
        bytes. Returns "" or why none came. For whoever has something to lose
        by a transfer that gets nowhere: a mirror can state a size and still
        not have the file. Not while the transfer runs."""
        try:
            with contextlib.closing(self._request(0)) as resp:
                resp.raise_for_status()
                self._refuse_web_page(resp)
                if not next(self._body(resp), b""):
                    raise _TransferCutShort("The mirror sent nothing. Try again later.")
        except (requests.exceptions.RequestException, DownloadError) as e:
            log.warning(f"{self.url} is not to be had: {e}")
            return describe_failure(e, self.url)
        return ""

    def _body(self, resp) -> Iterator[bytes]:
        """The body as it arrives. Waiting for a full chunk would keep a slow
        transfer from noticing a cancel(), and make it look silent, for as
        long as the chunk takes."""
        raw = getattr(resp, "raw", None)
        if hasattr(raw, "read1") and not self._is_encoded(resp):
            pieces = iter(lambda: raw.read1(CHUNK_BYTES) or b"", b"")
        else:
            pieces = iter(resp.iter_content(chunk_size=SMALL_CHUNK_BYTES))
        while True:
            self._read_since = time.monotonic()
            try:
                piece = next(pieces, None)
            except requests.exceptions.RequestException:
                raise
            except urllib3.exceptions.SSLError as e:
                raise requests.exceptions.SSLError(e) from e
            except (OSError, urllib3.exceptions.HTTPError, http.client.HTTPException) as e:
                raise requests.exceptions.ConnectionError(e) from e
            finally:
                self._read_since = None
            if piece is None:
                return
            yield piece

    @staticmethod
    def _refuse_web_page(resp) -> None:
        """.part is untouched by it: signed in, the user continues with it."""
        kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if kind in ("text/html", "application/xhtml+xml"):
            raise NotAnImageError(
                "The server sent a web page instead of the ISO. If this network has a "
                "login page, sign in and try again; otherwise try again later.")

    def _fetch(self, offset: int) -> None:
        """One attempt: ask from `offset` on, and write what comes."""
        # What .part should grow to, or at least what it holds.
        expected = max(self._meta["total"] if self._meta else 0, offset) if offset else 0
        resp = self._request(offset)
        try:
            if offset and resp.status_code == 416 and self._has_everything(resp, offset):
                self._already_complete(offset)
                return
            if offset and (resp.status_code == 416 or
                           (resp.status_code == 206 and not self._continues(resp, offset))):
                # The file on the server is not the one .part began.
                log.info(f"{self.url} does not continue the partial file; starting over")
                resp.close()
                offset = 0
                resp = self._request(0)
            resp.raise_for_status()
            self._refuse_web_page(resp)
            if resp.status_code != 206:
                offset = 0          # the whole file, whatever was asked for
                length = self._announced_length(resp)
                if 0 < length < expected // 10:
                    # Nor does an error message sent as plain text cost it.
                    # No release is a tenth of the one before.
                    raise NotAnImageError(
                        "The server sent something far too small to be the ISO. "
                        "Try again later.")
            self._write_response(resp, offset)
        finally:
            resp.close()

    @staticmethod
    def _is_encoded(resp) -> bool:
        """Compressed although it was asked not to be: sizes and offsets then
        count something else than the bytes that arrive here."""
        return (resp.headers.get("Content-Encoding") or "identity").lower() != "identity"

    @classmethod
    def _announced_length(cls, resp) -> int:
        """How many bytes the body will have, or 0 when that is not known."""
        length = str(resp.headers.get("Content-Length") or "")
        return int(length) if length.isdigit() and not cls._is_encoded(resp) else 0

    @staticmethod
    def _content_range(resp) -> Optional[tuple]:
        """(first byte or None, total or 0) as the Content-Range header says."""
        m = re.fullmatch(r"bytes (?:(\d+)-\d+|\*)/(\d+|\*)",
                         (resp.headers.get("Content-Range") or "").strip())
        if not m:
            return None
        return (int(m[1]) if m[1] else None), (int(m[2]) if m[2] != "*" else 0)

    def _has_everything(self, resp, offset: int) -> bool:
        """Whether a refused range means that there is nothing left to send."""
        total = (self._content_range(resp) or (None, 0))[1]
        if total:
            # Without a checksum an equal size alone proves nothing.
            return bool(self.sha256) and total == offset
        # Some servers name no size here; the checksum tells.
        return bool(self.sha256)

    def _continues(self, resp, offset: int) -> bool:
        """Whether a 206 goes on with the file that .part began.

        With a published checksum the bytes may come from any mirror. Without
        one nothing would notice two releases glued together, so the server
        has to name the same file: by its validator, or by date and size,
        which mirrors of one file share while each makes up its own validator.
        """
        span = self._content_range(resp)
        if span is None or span[0] != offset or self._is_encoded(resp):
            return False
        total, meta = span[1], self._meta
        if self.sha256:
            return True
        if not meta or not total or total != meta["total"]:
            return False
        etag = resp.headers.get("ETag") or ""
        if etag and etag == meta["etag"] and not etag.startswith("W/"):
            return True
        modified = resp.headers.get("Last-Modified") or ""
        return bool(modified) and modified == meta["last_modified"]

    def _write_response(self, resp, offset: int) -> None:
        length = self._announced_length(resp)
        total = length + offset if length else 0
        if offset:
            total = (self._content_range(resp) or (None, 0))[1] or total
        self._resumed = bool(offset)
        self.total_bytes = total
        self._check_space(total, offset, on_drive=self._size_on_drive())

        if not offset or self._meta is None:
            self._meta = {
                "url": self.url,
                "final_url": str(getattr(resp, "url", "") or self.url),
                "sha256": self.sha256,
                "etag": resp.headers.get("ETag") or "",
                "last_modified": resp.headers.get("Last-Modified") or "",
                "total": total,
                **{k: str(self.about.get(k) or "") for k in ABOUT_FIELDS},
            }
        # What this attempt is for, whoever began the file.
        self._meta[REPLACES] = self.about.get(REPLACES)
        self._store(_read_ahead(self._body(resp), self._check_halted), offset)

        # The file, not the counter: they part ways when the drive drops out.
        size = self._size_on_drive()
        if not size or (total and size < total):
            host = _host_of(self.url)
            raise _TransferCutShort(f"The mirror{f' ({host})' if host else ''} ended the "
                                    f"download too early. Try again later.")
        if total and size > total:
            self._discard()
            raise _TransferCutShort("The mirror sent more than it had announced. "
                                    "Try again later.")
        self.total_bytes = size
        if self._meta["total"] != size:
            self._meta["total"] = size
            self._save_meta(size)

    def _store(self, chunks: Iterable[bytes], offset: int) -> None:
        """Append `chunks` to .part from `offset` on, and flush it."""
        self._meter.reset()
        self.downloaded_bytes = self._started_at = offset
        with self._open_part(offset) as f:
            if offset == 0:
                # Before the first byte: a new file beside the old one's
                # record would later pass for the old file.
                with contextlib.suppress(OSError):
                    os.remove(self.meta_path)
                # With a published checksum the file is read back instead.
                self._hash = None if self.sha256 or self.archive else hashlib.sha256()
                self._hashed = 0
            self._save_meta(offset)
            self._report()
            unflushed, flush_at = 0, min(FIRST_FLUSH_BYTES, FLUSH_EVERY_BYTES)
            flushed_at = time.monotonic()
            try:
                for chunk in chunks:
                    self._check_halted()
                    if chunk:
                        self._meter.update(self.downloaded_bytes + len(chunk))
                        began = time.monotonic()
                        with self._on_drive():
                            f.write(chunk)
                        self._meter.wrote(time.monotonic() - began)
                        if self._hash is not None:
                            self._hash.update(chunk)
                            self._hashed += len(chunk)
                        self.downloaded_bytes += len(chunk)
                        unflushed += len(chunk)
                        began = time.monotonic()
                        if unflushed >= flush_at or began - flushed_at > FLUSH_AT_LEAST_SECONDS:
                            took = self._flush(f)
                            flushed_at = time.monotonic()
                            self._meter.flushed(flushed_at - began, unflushed)
                            unflushed, flush_at = 0, _next_flush(unflushed, took)
                        self._measure(unflushed)
            except (_Halted, _TransferCutShort, requests.exceptions.RequestException):
                if not self.is_cancelled:
                    self._recorded = (0, 0.0)
                    self._flush(f)      # the next attempt builds on these
                raise
            self._report("Finishing writing to the drive…", "flushing")
            self._flush(f)

    @contextlib.contextmanager
    def _open_part(self, offset: int):
        opened = []

        def open_it():
            f = _HeldBack(_open(self.part_path, "r+b" if offset else "wb", 0))
            self._opened_part = True
            opened.append(f)
            if offset:
                f.truncate(offset)
                f.seek(offset)
        self._when_free(open_it)
        try:
            yield opened[-1]
        finally:
            # Everything worth keeping was flushed, or its failure is already
            # on the way to the user. What is not is not written out for nothing.
            with contextlib.suppress(OSError, ValueError):
                opened[-1].close(write=not self.is_cancelled)

    def _flush(self, f) -> float:
        """Returns how long the drive took, without the wait for its turn."""
        with _turns.flush(self.device):
            if self.is_cancelled:
                raise _Halted()         # what is there is about to be deleted
            began = time.monotonic()
            with self._on_drive():
                flush_to_drive(f)
                size = f.tell()
            # Another file to write out. Once a while is enough: what is there
            # beyond the record is fetched again only after a crash.
            last, age = self._recorded
            if (size < last or size - last >= FLUSH_EVERY_BYTES // 2 or size == self.total_bytes
                    or began - age > RECORD_SECONDS or self.halted):
                self._save_meta(size)
                self._recorded = size, began
            took = time.monotonic() - began
        return took

    def _measure(self, unflushed: int) -> None:
        if time.monotonic() - self._last_report < PROGRESS_INTERVAL_SECONDS:
            return
        left = self.total_bytes - self.downloaded_bytes
        self.speed_mbps = self._meter.speed_mbps
        self.pace = self._meter.pace
        if self.total_bytes > 0:
            reserve(self, left)
            self.eta_seconds = self._meter.eta_seconds(left, unflushed)
        self._report()

    def _already_complete(self, size: int) -> None:
        """Every byte is here from before: only the rest is left to do."""
        log.info(f"{self.part_path} is complete already")
        self._resumed = True
        self.downloaded_bytes = self.total_bytes = size
        self._report("Finishing writing to the drive…", "flushing")
        with self._open_part(size) as f:
            self._flush(f)

    # ------------------------------------------------- once it is all there

    def _expected_digest(self) -> str:
        return self.sha256

    def _mismatch(self, expected: str, actual: str) -> str:
        # A corrupt ISO can still reach the expected byte count.
        log.warning(f"SHA-256 of {self.part_path} is {actual}, and should be {expected}")
        return ("The download does not match the project's checksum, so it was discarded. "
                "Try again.")

    def _verify(self) -> None:
        name = os.path.basename(self.dest_path)
        expected = self._expected_digest()
        if not expected and not self.archive and name.lower().endswith(".iso"):
            if not self._when_free(lambda: looks_like_iso(self.part_path), "read from"):
                self._discard()
                raise NotAnImageError(
                    "What the server sent is not an ISO image, so it was discarded. "
                    "The mirror may be out of order: try again later.")
        if not expected and self.archive:
            return              # each member has a checksum, read while unpacking
        size = self.downloaded_bytes
        if not expected and self._hash is not None and self._hashed == size:
            self.digest = self._hash.hexdigest()
            return
        step = self._phase_steps(self._verifying, "verifying", size)
        actual = self._when_free(lambda: sha256_of(self.part_path, on_block=step), "read from")
        if expected and actual != expected:
            raise ChecksumError(self._mismatch(expected, actual))
        if expected:
            log.info(f"SHA-256 of {name} verified.")
        self.digest = actual

    # ------------------------------------------- damaged on its way here

    def _verify_or_repair(self) -> None:
        try:
            self._verify()
        except ChecksumError:
            if not self._came_unguarded() or not self._repair():
                raise
            self._verify()

    def _came_unguarded(self) -> bool:
        """Over plain http, where nothing notices bytes that a network adapter
        or a filter damages. With https they end the connection, and are
        fetched again."""
        address = (self._meta or {}).get("final_url") or self.url
        return self._resumes and address.lower().startswith("http://")

    def _repair(self) -> bool:
        """Compare .part with what the server sends a second time, and settle
        each block that differs. A connection that damages one download
        damages the next one too, only elsewhere, so fetching it all again
        would not help. Returns whether anything was put right.
        """
        size = self._size_on_drive()
        step = self._phase_steps("Repairing the download", "verifying", size)
        at = differing = repaired = failures = 0
        log.info(f"Comparing {self.part_path} with {self.url} once more")
        with self._open_part(size) as f:
            while at < size:
                began_at = at
                try:
                    for block in self._blocks_again(at, size):
                        with self._on_drive("read from"):
                            f.seek(at)
                            have = f.read(len(block))
                        if have != block:
                            differing += 1
                            if differing > REPAIR_AT_MOST and differing * 4 > at // REPAIR_BLOCK_BYTES:
                                log.warning("Too much of it differs: it is another file")
                                return False
                            right = self._settle(at, size, [have, block])
                            if right != have:
                                with self._on_drive():
                                    f.seek(at)
                                    f.write(right)
                                repaired += 1
                        at += len(block)
                        step(at)
                except _NotTheSameFile as e:
                    log.warning(f"{self.url} cannot be compared: {e}")
                    return False
                except (requests.exceptions.RequestException, _TransferCutShort) as e:
                    self._check_halted()
                    failures = 1 if at > began_at else failures + 1
                    log.warning(f"Comparing was interrupted at {at}: {e}")
                    status = getattr(getattr(e, "response", None), "status_code", None)
                    allowed = len(RETRY_DELAYS_SECONDS)
                    if failures > allowed or not self._worth_retrying(e, status):
                        raise DownloadError(describe_failure(e, self.url)) from e
                    delay = max(RETRY_DELAYS_SECONDS[failures - 1], self._retry_after(e))
                    self._wait_before_retry(delay, failures, allowed, self._what_happened(e, status))
                    step = self._phase_steps("Repairing the download", "verifying", size)
            self._flush(f)
        log.info(f"{differing} blocks differed, {repaired} of them were damaged in the file")
        return repaired > 0

    def _settle(self, at: int, size: int, copies: List[bytes]) -> bytes:
        """The block at `at`: what two copies of it agree on."""
        end = at + len(copies[0])
        for _ in range(REPAIR_TRIES):
            copy = b"".join(self._blocks_again(at, size, end))
            if copy in copies:
                return copy
            copies.append(copy)
        raise ChecksumError("This connection damages what is downloaded, so the file was "
                            "discarded. Try another network.")

    def _blocks_again(self, at: int, size: int, end: int = 0) -> Iterator[bytes]:
        """The file from `at` on, in blocks, as the server sends it now."""
        with contextlib.closing(self._request(at, end)) as resp:
            resp.raise_for_status()
            if resp.status_code == 206:
                span = self._content_range(resp)
                same = span is not None and span[0] == at and span[1] in (0, size)
            else:
                same = not at and not end and self._announced_length(resp) in (0, size)
            if not same or self._is_encoded(resp):
                raise _NotTheSameFile(f"HTTP {resp.status_code}, "
                                      f"{resp.headers.get('Content-Range') or 'no range'}")
            left, buffer = (end or size) - at, bytearray()
            for piece in self._body(resp):
                self._check_halted()
                buffer += piece[:left - len(buffer)]
                while len(buffer) >= REPAIR_BLOCK_BYTES:
                    yield bytes(buffer[:REPAIR_BLOCK_BYTES])
                    del buffer[:REPAIR_BLOCK_BYTES]
                    left -= REPAIR_BLOCK_BYTES
                if len(buffer) >= left:
                    break
            if len(buffer) < left:
                raise _TransferCutShort("The mirror ended the download too early. "
                                        "Try again later.")
            if buffer:
                yield bytes(buffer)

    def _place(self) -> None:
        """Give the finished image its name, which replaces the old one."""
        if self.archive == "zip":
            # Unpacked under a name nothing boots or lists, then renamed: a
            # half-written image would otherwise sit in Managed_ISOs, offered
            # for adoption or deletion.
            unpacking = self.dest_path + ".unpacking"
            try:
                self._unpack(unpacking)
                self._swap(unpacking)
            finally:
                with contextlib.suppress(OSError):
                    os.remove(unpacking)
        else:
            self._swap(self.part_path)
        # The image is there: what is left over is litter, not a failure. So is
        # what a download of the same image had begun, when this is a copy.
        for infix in {self._infix, ""}:
            error = discard_files(self.dest_path, owner=self, infix=infix)
            if error:
                log.warning(error)
        log.info(f"Successfully finished: {self.dest_path}")

    def _choose(self, archive: zipfile.ZipFile) -> zipfile.ZipInfo:
        return _image_in(archive)

    def _unpack(self, target: str) -> None:
        def unpacked_size() -> int:
            with _open(self.part_path, "rb") as f, zipfile.ZipFile(f) as archive:
                return self._choose(archive).file_size
        try:
            size = self._when_free(unpacked_size, "read from")
            self._check_space(size)
            step = self._phase_steps("Unpacking", "unpacking", size)
            self.digest = self._when_free(
                lambda: extract_iso_from_zip(self.part_path, target, step, self._choose))
        except ArchiveError:
            self._discard()         # it will not get better
            raise
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as e:
            self._discard()
            raise ArchiveError("The downloaded archive is damaged, so it was discarded. "
                               "Start the download again.") from e

    def _swap(self, source: str) -> None:
        self._report("Finishing writing to the drive…", "flushing")

        def rename():
            if not self.overwrites and os.path.lexists(self.dest_path):
                raise DownloadError(f"A file named {os.path.basename(self.dest_path)} has turned "
                                    "up on the drive, and was not replaced.")
            try:
                os.replace(source, self.dest_path)
            except PermissionError:
                if os.name != "nt" or not os.path.exists(self.dest_path) \
                        or os.access(self.dest_path, os.W_OK):
                    raise
                # Windows does not replace a read-only file, which an ISO
                # copied from a disc is.
                os.chmod(self.dest_path, stat.S_IWRITE)
                os.replace(source, self.dest_path)

        which = "old" if os.path.exists(self.dest_path) else "new"
        self._when_free(rename, in_use=f"The {which} ISO is in use by another program. Close "
                                       f"it and start again" + (": what was downloaded is kept."
                                                                if self._resumes else "."))
        with _lock:
            # A cancel() that came during the rename came too late, and must
            # not hide that the image is there.
            self._placed = True
            self.is_cancelled = self.is_stopped = False
        _flush_folder(self._folder)


@dataclass
class Partial:
    """An unfinished download on the drive. Written by a VEIM that kept no
    record of it, only the filename and the size are known."""
    path: str
    filename: str               # the image it becomes
    size_bytes: int             # as far as it can be built on
    total_bytes: int = 0        # 0 when unknown
    key: str = ""
    flavor_id: str = ""
    display_name: str = ""
    version: str = ""
    url: str = ""
    replaces: Optional[str] = None      # see REPLACES; None when it is not known
    # What a CopyTask left when VEIM was killed. Nothing can go on with it.
    is_copy: bool = False

    @property
    def dest_path(self) -> str:
        return os.path.join(os.path.dirname(self.path), self.filename)


def find_partials(folder: str) -> List[Partial]:
    """The unfinished downloads in `folder` that no running task owns."""
    found = []
    try:
        names = sorted(os.listdir(folder), key=str.lower)
    except OSError as e:
        log.warning(f"Could not list {folder}: {e}")
        return found
    for name in names:
        stem = name[:-len(PART_SUFFIX)]
        is_copy = stem.lower().endswith(COPY_INFIX)
        image = stem[:-len(COPY_INFIX)] if is_copy else stem
        # A sidecar's own name does not end in an image's extension.
        if (not name.lower().endswith(PART_SUFFIX) or not is_bootable(image)
                or name.startswith("._")):
            continue
        dest_path = os.path.join(folder, image)
        try:
            size = os.path.getsize(os.path.join(folder, name))
        except OSError:
            continue            # finished or discarded since the listing
        if not size or _is_being_written(dest_path):
            continue
        meta = read_meta(os.path.join(folder, stem + META_SUFFIX)) or {}
        if meta:
            size = usable_bytes(size, meta, bool(meta["sha256"]))
        found.append(Partial(
            path=os.path.join(folder, name), filename=image, size_bytes=size, is_copy=is_copy,
            total_bytes=meta.get("total", 0), url=meta.get("url", ""),
            replaces=meta.get(REPLACES),
            **{field: meta.get(field, "") for field in ABOUT_FIELDS}))
    return found


def discard_partial(partial: Partial) -> str:
    """Delete an unfinished download. Returns "" or what went wrong."""
    if _is_being_written(partial.dest_path):
        return f"{partial.filename} is being downloaded."
    return discard_files(partial.dest_path, infix=COPY_INFIX if partial.is_copy else "")


class LocalFileTask(DownloadTask):
    """Put an image on the drive that is on this computer, at `source_path`.

    It is flushed and put in place like a download. Reading the source again
    costs little, so an unfinished copy is not kept and nothing resumes. The
    copy is always read back and compared with what was read from the source.
    """
    _resumes = False
    _infix = COPY_INFIX
    _disconnected = DISCONNECTED
    _verifying = "Verifying the copy"
    source_path = ""

    def _receive(self) -> None:
        name = os.path.basename(self.source_path)
        try:
            if os.path.exists(self.dest_path) and os.path.samefile(self.source_path,
                                                                   self.dest_path):
                raise DownloadError(f"{name} is already in this place on the drive.")
            total = os.path.getsize(self.source_path)
            source = open(self.source_path, "rb")
        except OSError as e:
            raise DownloadError(f"Could not read {name}: {e.strerror or e}") from e
        with source:
            if not total:
                raise DownloadError(f"{name} is empty.")
            self.total_bytes = total
            self._check_space(total, on_drive=self._size_on_drive())
            # Should VEIM be killed, this tells what the partial file is.
            self._meta = {"total": total,
                          **{k: str(self.about.get(k) or "") for k in ABOUT_FIELDS}}
            self._store(self._blocks(source, name), 0)
        if self._size_on_drive() != total:
            raise DownloadError(f"{name} changed while it was being copied. Try again.")

    @staticmethod
    def _blocks(source, name: str) -> Iterator[bytes]:
        try:
            yield from iter(lambda: source.read(BLOCK_BYTES), b"")
        except OSError as e:
            raise DownloadError(f"Could not read {name}: {e.strerror or e}") from e

    def _store(self, chunks: Iterable[bytes], offset: int) -> None:
        super()._store(chunks, offset)
        self._source_digest = self._hash.hexdigest()

    def _expected_digest(self) -> str:
        return self._source_digest

    def _mismatch(self, expected: str, actual: str) -> str:
        return ("The copy on the drive differs from the original, so it was discarded. "
                "The drive may be damaged.")


class CopyTask(LocalFileTask):
    """Bring in an image of the user's. A paused download of the same image
    gives way to it once it is there."""

    def __init__(self, source_path: str, dest_path: str, about: Optional[dict] = None):
        super().__init__("", dest_path, about=about)
        self.source_path = source_path
        self.overwrites = False

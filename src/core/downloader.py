import contextlib
import errno
import os
import re
import time
import hashlib
import threading
import zipfile
import requests
import shutil
import urllib3
from collections import deque
from typing import Callable, Iterator, Optional
from urllib.parse import urlparse
from src.core.logger import log
from src.core.recipe_base import ScrapeError
from src.core.ventoy_config import is_bootable

# Speed is averaged over this window; a single chunk-to-chunk sample measures
# TCP jitter, not throughput.
SPEED_WINDOW_SECONDS = 6.0

# How often the UI is told about progress.
PROGRESS_INTERVAL_SECONDS = 0.5

# Weight of a new ETA estimate against the running one.
ETA_SMOOTHING = 0.2

# Pauses before each retry of a transfer that stopped without making
# progress. A dropped Wi-Fi link or a router coming back takes tens of
# seconds; retrying four times inside six seconds was giving up in the
# middle of that. An attempt that did move the file forward resets the
# count: a flaky link that stalls every few hundred megabytes is not four
# failures, it is one download that needs resuming.
RETRY_DELAYS_SECONDS = (2, 5, 10, 20)

# Bytes each running transfer still has to write, by task. A free-space check
# that looked only at the disk let six downloads start at once onto a drive
# with room for two: each one, on its own, fitted.
_reservations: dict = {}
_reservations_lock = threading.Lock()


def reserved_bytes(except_task=None) -> int:
    """What the transfers in flight are still going to write."""
    with _reservations_lock:
        return sum(n for t, n in _reservations.items() if t is not except_task)


def _reserve(task, remaining: int) -> None:
    with _reservations_lock:
        _reservations[task] = max(remaining, 0)


def _release(task) -> None:
    with _reservations_lock:
        _reservations.pop(task, None)


def _headers_for(url: str) -> dict:
    ua = ("curl/8.4.0" if ("sourceforge" in url or "ibiblio" in url)
          else "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
    return {"User-Agent": ua, "Accept": "*/*"}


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
    return free - reserved_bytes()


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
    kinds = (requests.exceptions.Timeout, urllib3.exceptions.TimeoutError, TimeoutError)
    return any(isinstance(e, kinds) or "timed out" in str(e) for e in _chain(exc))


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
        return f"{reason[:1].upper()}{reason[1:]}. Check your connection."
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
        return f"Could not reach the mirror{where}. Check your connection."
    if isinstance(exc, OSError) and not isinstance(exc, requests.exceptions.RequestException):
        if _is_gone(exc):
            return "The drive was disconnected. Plug it back in and try again."
        reason = getattr(exc, "strerror", None) or str(exc)
        return f"Could not write to the drive: {reason}"

    text = str(exc).strip() or exc.__class__.__name__
    return text if len(text) <= 200 else text[:197] + "..."


def extract_iso_from_zip(zip_path: str, dest_path: str) -> None:
    """Unpack the single bootable image inside `zip_path` to `dest_path`.

    Some projects publish only a zipped image - Memtest86+ ships
    mt86plus_<ver>_x86_64.iso.zip and no plain .iso at all. Ventoy boots the
    image, not the archive, so writing the archive to the drive would leave
    the user with something that silently never appears in the boot menu.
    """
    with zipfile.ZipFile(zip_path) as archive:
        members = [m for m in archive.infolist()
                   if not m.is_dir() and is_bootable(m.filename)]
        if len(members) != 1:
            raise ArchiveError(
                f"expected exactly one bootable image inside the archive, found {len(members)}"
            )
        member = members[0]
        with archive.open(member) as src, open(dest_path, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)


def sha256_of(path: str, chunk_size: int = 1024 * 1024) -> str:
    """Stream a file through SHA-256.

    ISOs run to several GB, so this reads in chunks rather than loading the
    file into memory.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()

class RateMeter:
    """Sliding-window transfer rate, with a damped ETA.

    Measuring speed as `bytes_since_last / elapsed_since_last` makes the
    readout a sample of instantaneous jitter rather than of throughput: at a
    0.4s sample interval the figure swung between a fraction of and several
    times the real rate, and dividing the remaining bytes by that number
    produced an ETA that looked random on every refresh.

    Averaging over a window of several seconds gives a speed that tracks real
    changes but ignores chunk-to-chunk noise, and easing the ETA toward each
    new estimate stops it snapping around when the speed does shift.
    """

    def __init__(self, window: float = SPEED_WINDOW_SECONDS,
                 smoothing: float = ETA_SMOOTHING):
        self.window = window
        self.smoothing = smoothing
        self._samples: deque = deque()   # (timestamp, cumulative_bytes)
        self._eta: Optional[float] = None

    def reset(self, downloaded_bytes: int = 0):
        """Start a fresh window - after a retry, the old samples are meaningless."""
        self._samples.clear()
        self._samples.append((time.monotonic(), downloaded_bytes))
        self._eta = None

    def update(self, downloaded_bytes: int) -> None:
        now = time.monotonic()
        self._samples.append((now, downloaded_bytes))
        # Keep one sample older than the window, so a full span stays available.
        while len(self._samples) > 2 and now - self._samples[1][0] >= self.window:
            self._samples.popleft()

    @property
    def speed_mbps(self) -> float:
        if len(self._samples) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
        span = t1 - t0
        if span <= 0:
            return 0.0
        return ((b1 - b0) / span) / (1024 * 1024)

    def eta_seconds(self, remaining_bytes: int) -> int:
        """Damped seconds-remaining estimate, or 0 when it cannot be known."""
        speed = self.speed_mbps
        if remaining_bytes <= 0:
            return 0
        if speed <= 0:
            # Keep the last estimate rather than flashing "--" during a stall.
            return int(self._eta) if self._eta else 0

        estimate = remaining_bytes / (speed * 1024 * 1024)
        if self._eta is None:
            self._eta = estimate
        else:
            self._eta += (estimate - self._eta) * self.smoothing
        return max(0, int(self._eta))


class DownloadTask:
    def __init__(self, url: str, dest_path: str,
                 session: Optional[requests.Session] = None, sha256: str = "",
                 archive: str = ""):
        self.url = url
        self.dest_path = dest_path
        self.part_path = dest_path + ".part"
        # Published checksum, verified before .part is promoted to .iso.
        self.sha256 = (sha256 or "").strip().lower()
        # "zip" when the fetched file is an archive to unpack, "" for a raw ISO.
        self.archive = (archive or "").strip().lower()
        self.session = session or requests.Session()
        
        self.is_cancelled = False
        # What the row shows in place of the speed while the transfer is
        # between attempts: "Connection lost, retrying in 5 s (2 of 4)".
        self.note = ""
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.speed_mbps = 0.0
        self.eta_seconds = 0
        self._meter = RateMeter()

    def cancel(self):
        self.is_cancelled = True
        log.info(f"Download cancellation requested for {self.dest_path}")

    def start_async(self, progress_callback: Optional[Callable[['DownloadTask'], None]] = None,
                    completion_callback: Optional[Callable[[bool, str], None]] = None):
        threading.Thread(
            target=self._run,
            args=(progress_callback, completion_callback),
            daemon=True
        ).start()

    def _run(self, progress_cb, completion_cb):
        try:
            self._transfer(progress_cb, completion_cb)
        finally:
            _release(self)

    def _check_space(self, dest_dir: str) -> None:
        """Raise unless this transfer fits beside the ones already running.

        Their .part files have taken their bytes off the disk already; what
        they have still to write has not, so it is counted here.
        """
        total, used, free = shutil.disk_usage(dest_dir)
        remaining = ((self.total_bytes - self.downloaded_bytes)
                     if self.total_bytes > 0 else 1024 ** 3)
        others = reserved_bytes(except_task=self)
        if free - others < remaining:
            gb = lambda n: round(n / (1024 ** 3), 2)
            detail = (f"{gb(free)} GB, of which {gb(others)} GB is spoken for by "
                      f"downloads already running" if others else f"{gb(free)} GB")
            raise InsufficientSpaceError(
                f"Not enough space on drive! Required: {gb(remaining)} GB, "
                f"Available: {detail}")
        _reserve(self, remaining)

    def _wait_before_retry(self, seconds: int, attempt: int, max_retries: int,
                           progress_cb) -> bool:
        """Pause before the next attempt, telling the row so. False if
        cancelled meanwhile - a Cancel pressed during the wait must not be
        answered by another attempt."""
        self.speed_mbps = 0.0
        self.eta_seconds = 0
        deadline = time.monotonic() + seconds
        while not self.is_cancelled:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.note = (f"Connection lost, retrying in {int(left) + 1} s "
                         f"({attempt} of {max_retries})")
            if progress_cb:
                progress_cb(self)
            time.sleep(min(0.5, left))
        self.note = f"Reconnecting ({attempt} of {max_retries})…"
        if progress_cb and not self.is_cancelled:
            progress_cb(self)
        return not self.is_cancelled

    def _transfer(self, progress_cb, completion_cb):
        dest_dir = os.path.dirname(self.dest_path)
        os.makedirs(dest_dir, exist_ok=True)

        max_retries = len(RETRY_DELAYS_SECONDS)
        retry_count = 0             # consecutive attempts that got nowhere
        mode = "wb"

        if os.path.exists(self.part_path) and os.path.getsize(self.part_path) > 0:
            self.downloaded_bytes = os.path.getsize(self.part_path)
            mode = "ab"
        else:
            self.downloaded_bytes = 0

        while retry_count <= max_retries and not self.is_cancelled:
            attempt_start = self.downloaded_bytes
            try:
                log.info(f"Download attempt {retry_count + 1}/{max_retries + 1}: {self.url} (offset {self.downloaded_bytes})")
                self.note = ""

                headers = _headers_for(self.url)
                ua = headers["User-Agent"]
                if self.downloaded_bytes > 0:
                    headers["Range"] = f"bytes={self.downloaded_bytes}-"

                resp = self.session.get(self.url, headers=headers, stream=True, timeout=(20, 90), allow_redirects=True)
                
                # Cloudflare curl fallback
                if resp.status_code == 403 and "curl" not in ua:
                    resp.close()
                    headers["User-Agent"] = "curl/8.4.0"
                    resp = self.session.get(self.url, headers=headers, stream=True, timeout=(20, 90), allow_redirects=True)

                if resp.status_code == 416:
                    # Range not satisfiable -> server already finished or doesn't support range
                    log.info("Range not satisfiable (416), restarting from beginning.")
                    self.downloaded_bytes = 0
                    mode = "wb"
                    if "Range" in headers:
                        del headers["Range"]
                    resp = self.session.get(self.url, headers=headers, stream=True, timeout=(20, 90), allow_redirects=True)

                if resp.status_code == 200 and self.downloaded_bytes > 0:
                    # Server didn't honor range request, restart from 0
                    self.downloaded_bytes = 0
                    mode = "wb"

                resp.raise_for_status()

                content_len = resp.headers.get("Content-Length")
                if content_len:
                    if resp.status_code == 206:
                        self.total_bytes = self.downloaded_bytes + int(content_len)
                    else:
                        self.total_bytes = int(content_len)

                self._check_space(dest_dir)

                chunk_size = 128 * 1024  # 128 KB chunks
                # Samples from before a stall describe a connection that is gone.
                self._meter.reset(self.downloaded_bytes)
                last_emit = time.monotonic()

                with open(self.part_path, mode) as f:
                    for chunk in resp.iter_content(chunk_size=chunk_size):
                        if self.is_cancelled:
                            f.close()
                            with contextlib.suppress(OSError):
                                os.remove(self.part_path)
                            if completion_cb:
                                completion_cb(False, "Cancelled by user")
                            return

                        if chunk:
                            f.write(chunk)
                            self.downloaded_bytes += len(chunk)
                            self._meter.update(self.downloaded_bytes)

                            now = time.monotonic()
                            if now - last_emit >= PROGRESS_INTERVAL_SECONDS:
                                last_emit = now
                                if self.total_bytes > 0:
                                    _reserve(self, self.total_bytes - self.downloaded_bytes)
                                self.speed_mbps = self._meter.speed_mbps
                                if self.total_bytes > 0:
                                    self.eta_seconds = self._meter.eta_seconds(
                                        self.total_bytes - self.downloaded_bytes
                                    )

                                if progress_cb:
                                    progress_cb(self)

                if self.total_bytes > 0 and self.downloaded_bytes < self.total_bytes:
                    raise DownloadError(f"Incomplete download: {self.downloaded_bytes}/{self.total_bytes} bytes")

                # A corrupt ISO can still reach the expected byte count.
                if self.sha256:
                    log.info(f"Verifying SHA-256 for {os.path.basename(self.dest_path)}...")
                    actual = sha256_of(self.part_path)
                    if actual != self.sha256:
                        with contextlib.suppress(OSError):
                            os.remove(self.part_path)
                        raise ChecksumError(
                            "Downloaded file failed its SHA-256 check "
                            f"(expected {self.sha256[:16]}..., got {actual[:16]}...). "
                            "The file was discarded."
                        )
                    log.info("SHA-256 verified.")

                if self.archive == "zip":
                    log.info(f"Extracting ISO from archive for {os.path.basename(self.dest_path)}...")
                    # Replace the old file, as os.replace() does for a raw ISO,
                    # rather than write into it: a read-only one cannot be
                    # opened for writing, and a symlink would be written through.
                    with contextlib.suppress(OSError):
                        os.remove(self.dest_path)
                    # Unpacked under a name nothing boots or lists, then
                    # renamed: a half-written image would otherwise sit in
                    # Managed_ISOs, offered for adoption or deletion.
                    unpacking = self.dest_path + ".unpacking"
                    try:
                        extract_iso_from_zip(self.part_path, unpacking)
                        os.replace(unpacking, self.dest_path)
                    finally:
                        with contextlib.suppress(OSError):
                            os.remove(unpacking)
                    os.remove(self.part_path)
                else:
                    os.replace(self.part_path, self.dest_path)
                log.info(f"Download successfully finished: {self.dest_path}")

                if progress_cb:
                    progress_cb(self)
                if completion_cb:
                    completion_cb(True, "Success")
                return

            except (ChecksumError, ArchiveError, InsufficientSpaceError) as e:
                # Retrying fixes none of these.
                log.error(f"Download could not be finalised for {self.url}: {e}")
                if completion_cb:
                    completion_cb(False, describe_failure(e, self.url))
                return
            except (requests.exceptions.RequestException, DownloadError, IOError) as e:
                if self.downloaded_bytes > attempt_start:
                    # The link dropped, but this attempt moved the file on.
                    # Resuming is not a retry; only getting nowhere is.
                    retry_count = 0
                retry_count += 1
                log.warning(f"Download interrupted (attempt {retry_count} of "
                            f"{max_retries + 1} without progress): {e}")
                if retry_count > max_retries or self.is_cancelled:
                    log.error(f"Download failed for {self.url} after {max_retries} retries: {e}")
                    if self.is_cancelled:
                        with contextlib.suppress(OSError):
                            os.remove(self.part_path)
                    if completion_cb:
                        completion_cb(False, describe_failure(e, self.url))
                    return
                # Resume with "ab" after a pause the row can see counting down.
                mode = "ab"
                if not self._wait_before_retry(RETRY_DELAYS_SECONDS[retry_count - 1],
                                               retry_count, max_retries, progress_cb):
                    with contextlib.suppress(OSError):
                        os.remove(self.part_path)
                    if completion_cb:
                        completion_cb(False, "Cancelled by user")
                    return
            except Exception as e:
                log.exception(f"Fatal error during download: {e}")
                if completion_cb:
                    completion_cb(False, describe_failure(e, self.url))
                return


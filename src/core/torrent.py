"""Downloads by BitTorrent, for images a project publishes in no other way.

libtorrent talks to the peers and checks every piece. What it writes is the
same `<image>.part` with the same record beside it, and what follows - the
flush, the published checksum, the rename - is DownloadTask's.

Nothing here opens a port: a firewall asks its user about a program that does,
and an image arrives without. libtorrent announces itself only for a port it
listens on, so the trackers are asked here, and it is told who to connect to.
It exchanges further addresses with those.

Pieces are fetched more or less in order. exFAT, which Ventoy's partition has,
knows no holes in a file: a write far past its end makes the drive fill
everything before it first. libtorrent's own sequential mode is not enough. It
takes pieces from anywhere when a peer offers them, so those too far ahead are
kept from it.
"""
import contextlib
import ipaddress
import os
import socket
import struct
import threading
import time
from collections import deque
from typing import Callable, Deque, List, NamedTuple, Optional, Tuple
from urllib.parse import quote, urlparse

import requests

from src.core import downloader
from src.core.bt_library import library
from src.core.downloader import (
    ABOUT_FIELDS, PROGRESS_INTERVAL_SECONDS, REPLACES, DownloadError, DownloadTask, TIMEOUTS,
    describe_failure, flush_to_drive, read_meta)
from src.core.logger import log

# A .torrent for a 20 GB image is about 2 MB.
MAX_TORRENT_BYTES = 16 * 1024 * 1024
# What others may have while the download runs. Ends with it.
UPLOAD_BYTES_PER_SECOND = 256 * 1024
MAX_CONNECTIONS = 120
PEERS_WANTED = 200
# How often a tracker is asked again, unless it wants more time than that.
ANNOUNCE_SECONDS = 300
ANNOUNCE_AT_LEAST_SECONDS = 60
# How long nothing may arrive before the download is given up. What is there
# is kept.
PATIENCE_SECONDS = 180
STEP_SECONDS = 0.25
# How far ahead of the first missing byte may be fetched. Enough for a peer
# that never delivers to be noticed before the others run out of work.
AHEAD_BYTES = 256 * 1024 * 1024


class Answer(NamedTuple):
    """What a tracker said."""
    peers: List[Tuple[str, int]]
    seeds: int
    again_after: float


def _addresses(packed: bytes, width: int, family: int) -> List[Tuple[str, int]]:
    step = width + 2
    return [(socket.inet_ntop(family, packed[i:i + width]),
             struct.unpack(">H", packed[i + width:i + step])[0])
            for i in range(0, len(packed) - step + 1, step)]


def _peers_in(reply: dict) -> List[Tuple[str, int]]:
    peers = reply.get(b"peers") or b""
    if isinstance(peers, bytes):
        found = _addresses(peers, 4, socket.AF_INET)
    else:
        found = [(p[b"ip"].decode("ascii", "replace"), p[b"port"]) for p in peers
                 if isinstance(p, dict) and b"ip" in p and b"port" in p]
    return found + _addresses(reply.get(b"peers6") or b"", 16, socket.AF_INET6)


def _trackers_in(parsed: dict) -> List[str]:
    """Those asked over HTTP, in the order the torrent gives them."""
    tiers = parsed.get(b"announce-list") or [[parsed.get(b"announce", b"")]]
    urls = [url.decode("utf-8", "replace") for tier in tiers if isinstance(tier, list)
            for url in tier if isinstance(url, bytes)]
    return [url for url in dict.fromkeys(urls) if urlparse(url).scheme in ("http", "https")]


def _is_reachable(peer: Tuple[str, int], from_here: bool) -> bool:
    """Whether to connect there: not to this computer or its network because
    a tracker out there says so."""
    try:
        return peer[1] > 0 and (ipaddress.ip_address(peer[0]).is_global or from_here)
    except ValueError:
        return False


class _Job:
    """One thing done on a thread that does not keep the program from ending."""

    def __init__(self, work: Callable[[], object]):
        self._work, self._result, self._error = work, None, None
        self._thread = threading.Thread(target=self._run, name="torrent-flush", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self._result = self._work()
        except BaseException as e:
            self._error = e

    def is_over(self) -> bool:
        return not self._thread.is_alive()

    def result(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._result


class _Window:
    """The part of the image libtorrent may fetch now."""

    def __init__(self, handle, torrent):
        self._handle, self._pieces = handle, torrent.num_pieces()
        self._length = max(AHEAD_BYTES // torrent.piece_length(), 8)
        self._end = -1

    def move(self) -> None:
        if self._end >= self._pieces:
            return
        have = self._handle.status(library().torrent_handle.query_pieces).pieces
        first = next((i for i, there in enumerate(have) if not there), self._pieces)
        end = min(first + self._length, self._pieces)
        # Not for every piece: each time all of them are gone through.
        if end - self._end >= self._length // 16 or end == self._pieces:
            self._end = end
            self._handle.prioritize_pieces([4] * end + [0] * (self._pieces - end))


class TorrentTask(DownloadTask):
    """As DownloadTask, with the address of a .torrent file as `url`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._torrent = None            # its metadata, once fetched
        self._flush_at = downloader.FIRST_FLUSH_BYTES
        self._flushing: Optional[_Job] = None
        self._paces: Deque[Tuple[int, float]] = deque(maxlen=4)     # of the last flushes
        self._limit = 0
        self._trackers: List[str] = []
        self._peer_id = b"-LT2000-" + os.urandom(12)

    # ------------------------------------------------- the .torrent file

    def _metadata(self):
        """The parsed .torrent. Raises for one that is not a single image."""
        if self._torrent is not None:
            return self._torrent
        lt = library()
        if lt is None:
            raise DownloadError("This ISO is shared by BitTorrent only, and this copy of VEIM "
                                "came without support for that.")
        resp = self.session.get(self.url, headers=downloader._headers_for(self.url),
                                timeout=TIMEOUTS, stream=True)
        try:
            resp.raise_for_status()
            self._refuse_web_page(resp)
            data = b""
            for block in resp.iter_content(64 * 1024):
                self._check_halted()
                data += block
                if len(data) > MAX_TORRENT_BYTES:
                    raise DownloadError("The torrent file is far too large to be one.")
        finally:
            resp.close()
        try:
            parsed = lt.bdecode(data)
            torrent = lt.torrent_info(parsed)
        except Exception as e:
            log.warning(f"{self.url} cannot be read: {e}")
            raise DownloadError("The torrent file of this ISO is damaged. "
                                "Try again later.") from e
        if torrent.num_files() != 1:
            raise DownloadError("This torrent holds more than one file, which VEIM cannot "
                                "put on the drive.")
        self._torrent, self._trackers = torrent, _trackers_in(parsed)
        return torrent

    def size(self) -> int:
        try:
            return self._metadata().total_size()
        except (requests.exceptions.RequestException, DownloadError) as e:
            log.warning(f"Could not learn the size of {self.url}: {e}")
            return 0

    def try_out(self) -> str:
        try:
            torrent = self._metadata()
            if self._ask_trackers(torrent, "", 0).peers:
                return ""
            return "Nobody is sharing this ISO right now. Try again later."
        except (requests.exceptions.RequestException, DownloadError) as e:
            return describe_failure(e, self.url)

    # ------------------------------------------------------ the trackers

    def _ask_trackers(self, torrent, event: str, done: int) -> Answer:
        """The first answer from any of its trackers. Raises when all fail."""
        error: Optional[Exception] = None
        for url in self._trackers:
            self._check_halted_unless(event)
            try:
                return self._announce(url, torrent, event, done)
            except (requests.exceptions.RequestException, DownloadError) as e:
                log.info(f"Tracker {url} did not answer: {e}")
                error = error or e
        raise error or DownloadError("This torrent names no tracker VEIM can ask.")

    def _check_halted_unless(self, event: str) -> None:
        if event != "stopped":          # which is said because it was halted
            self._check_halted()

    def _announce(self, url: str, torrent, event: str, done: int) -> Answer:
        # By hand: requests would encode the hash, which is no text.
        query = "&".join(f"{name}={value}" for name, value in {
            "info_hash": quote(torrent.info_hash().to_bytes(), safe=""),
            "peer_id": quote(self._peer_id, safe=""),
            # No port is open. Trackers refuse 0; whoever tries this is refused.
            "port": 6881, "uploaded": 0, "downloaded": 0,
            "left": max(torrent.total_size() - done, 0), "compact": 1,
            "numwant": 0 if event == "stopped" else PEERS_WANTED,
            **({"event": event} if event else {}),
        }.items())
        resp = self.session.get(url + ("&" if "?" in url else "?") + query,
                                headers=downloader._headers_for(url),
                                timeout=5 if event == "stopped" else TIMEOUTS)
        resp.raise_for_status()
        try:
            reply = library().bdecode(resp.content)
        except Exception as e:
            raise DownloadError("The tracker gave no usable answer.") from e
        if not isinstance(reply, dict):
            raise DownloadError("The tracker gave no usable answer.")
        if b"failure reason" in reply:
            said = reply[b"failure reason"].decode("utf-8", "replace")[:100]
            raise DownloadError(f"The tracker refused: {said}")

        def number(name: bytes) -> int:
            value = reply.get(name)
            return value if isinstance(value, int) and value > 0 else 0
        wait = max(number(b"min interval") or min(number(b"interval") or ANNOUNCE_SECONDS,
                                                  ANNOUNCE_SECONDS), ANNOUNCE_AT_LEAST_SECONDS)
        try:
            here = ipaddress.ip_address(urlparse(url).hostname or "").is_loopback
        except ValueError:
            here = False
        peers = [p for p in _peers_in(reply) if _is_reachable(p, from_here=here)]
        return Answer(peers, number(b"complete"), wait)

    # ------------------------------------------------------ the transfer

    def _receive(self) -> None:
        self._report("Reading the torrent file…")
        try:
            torrent = self._metadata()
        except requests.exceptions.RequestException as e:
            self._check_halted()
            raise DownloadError(describe_failure(e, self.url)) from e
        self.total_bytes = total = torrent.total_size()
        kept = self._keep_what_fits(total)
        self._resumed = bool(kept)
        self.downloaded_bytes = kept
        self._check_space(total, kept, on_drive=kept)
        self._meta = {
            "url": self.url, "final_url": self.url, "sha256": self.sha256,
            "etag": "", "last_modified": "", "total": total,
            **{k: str(self.about.get(k) or "") for k in ABOUT_FIELDS},
            REPLACES: self.about.get(REPLACES),
        }
        self._save_meta(kept)
        self._opened_part = True
        session, handle = self._open_session(torrent)
        done = 0
        try:
            done = self._let_run(session, handle, torrent, total)
        finally:
            done = done or handle.status().total_done
            if self._flushing is not None:      # it still asks about the torrent
                with contextlib.suppress(downloader._Halted, DownloadError):
                    self._flushing.result()     # what went wrong shows again below
            self._close_session(session, handle)
            if not self.is_cancelled:
                with downloader._turns.flush(self.device):
                    with self._on_drive():
                        self._flush_part()
                    self._save_meta(done)
        size = self._size_on_drive()
        if size != total:
            self._discard()
            raise DownloadError("The file on the drive has not the size it should have, so it "
                                "was discarded. The drive may be damaged.")
        self.downloaded_bytes = total

    def _keep_what_fits(self, total: int) -> int:
        """The size of a .part this download can go on with. Each of its
        pieces is checked, so only another release is not worth the reading."""
        size = self._size_on_drive()
        if not size:
            return 0
        meta = read_meta(self.meta_path) or {}
        other = (meta.get("total") not in (0, None, total)
                 or (self.sha256 and meta.get("sha256") and meta["sha256"] != self.sha256))
        if other or size > total:
            self._discard()
            return 0
        return size

    def _open_session(self, torrent):
        lt = library()
        wanted = {
            "listen_interfaces": "", "enable_dht": False, "enable_lsd": False,
            "enable_upnp": False, "enable_natpmp": False,
            # Both need the port that is not opened.
            "enable_outgoing_utp": False, "enable_incoming_utp": False,
            "connections_limit": MAX_CONNECTIONS,
            "upload_rate_limit": UPLOAD_BYTES_PER_SECOND,
            # Or it is used up by acknowledging what arrives, which held every
            # download at less than 10 MB/s.
            "rate_limit_ip_overhead": False,
            # It would drop everybody each time all it may fetch is there.
            "close_redundant_connections": False, "seeding_outgoing_connections": True,
            # Plain writes. A drive pulled out from under a memory mapping
            # ends the program.
            "disk_write_mode": 0,
            # When it is written out is decided here; see _DriveTurns.
            "disk_io_write_mode": 0,
            "alert_mask": (lt.alert.category_t.error_notification
                           | lt.alert.category_t.status_notification
                           | lt.alert.category_t.storage_notification),
        }
        known = lt.default_settings()
        session = lt.session({k: v for k, v in wanted.items() if k in known})
        params = lt.add_torrent_params()
        params.ti = torrent
        params.save_path = self._folder
        params.renamed_files = {0: os.path.basename(self.part_path)}
        params.flags = ((params.flags | lt.torrent_flags.sequential_download)
                        & ~lt.torrent_flags.auto_managed & ~lt.torrent_flags.paused)
        return session, session.add_torrent(params)

    def _let_run(self, session, handle, torrent, total: int) -> int:
        """Return once every piece is on the drive and has its checksum."""
        checking = ("checking_files", "checking_resume_data", "queued_for_checking")
        step = None
        while str(handle.status().state) in checking:
            self._check_halted()
            self._raise_drive_errors(session)
            if step is None and self._resumed:
                step = self._phase_steps("Checking what is there", "checking", total)
            if step:
                step(int(handle.status().progress * total))
            time.sleep(STEP_SECONDS)

        window = _Window(handle, torrent)
        window.move()
        self._meter.reset()
        done = flushed = seen = handle.status().total_done
        self._started_at = self.downloaded_bytes = done
        ask_at, told, last_arrival = 0.0, False, time.monotonic()
        self._report("Looking for others who have this file…")
        while True:
            self._check_halted()
            self._raise_drive_errors(session)
            status = handle.status()
            done = status.total_done
            now = time.monotonic()
            if done > seen:             # not what comes again after a failed check
                last_arrival = now
            # Also without news: a piece can pass its check long after its last
            # bytes were counted, and only that moves the window.
            window.move()
            if done > seen:
                seen = self.downloaded_bytes = done
                self._meter.update(done)
                if now - self._last_report >= PROGRESS_INTERVAL_SECONDS or not told:
                    told = True
                    self._measure_or_show()
            # Not `done`: that counts what has arrived and not been checked.
            if status.is_seeding:
                done = total
                break
            flushed = self._write_out(handle, done, flushed)
            if now >= ask_at:
                ask_at = now + self._find_peers(handle, torrent, done)
            silent = now - last_arrival
            if silent > PATIENCE_SECONDS:
                raise DownloadError("Nobody who shares this ISO is sending it right now. "
                                    "Try again later: what was downloaded is kept.")
            if silent > 10 and now - self._last_report >= PROGRESS_INTERVAL_SECONDS:
                self._report("Looking for others who have this file…")
            time.sleep(STEP_SECONDS)
        self._report("Finishing writing to the drive…", "flushing")
        return done

    def _write_out(self, handle, done: int, flushed: int) -> int:
        """Have a thread flush, while this one keeps the peers at work. Returns
        how much is on the drive. No more arrives than the drive takes, or the
        rest of the image would pile up in memory."""
        if self._flushing is not None and self._flushing.is_over():
            before, seconds = self._flushing.result()
            self._flushing = None
            self._paces.append((before - flushed, seconds))
            flushed = max(flushed, before)
        waiting = done - flushed
        if self._flushing is None and waiting >= self._flush_at:
            began = time.monotonic()
            self._flushing = _Job(
                lambda: (self._flush_in_turn(handle, waiting), time.monotonic() - began))
        limit = 0
        if waiting > 2 * downloader.FLUSH_EVERY_BYTES and self._paces:
            taken = sum(size for size, _ in self._paces) / max(
                sum(seconds for _, seconds in self._paces), 0.001)
            limit = max(int(taken), 1024 * 1024)
        if limit != self._limit:
            self._limit = limit
            handle.set_download_limit(limit)
        return flushed

    def _measure_or_show(self) -> None:
        self._last_report = 0.0
        self._measure(0)

    def _find_peers(self, handle, torrent, done: int) -> float:
        """Tell libtorrent whom to connect to. Returns when to ask again."""
        try:
            answer = self._ask_trackers(torrent, "" if self._answered else "started", done)
        except (requests.exceptions.RequestException, DownloadError) as e:
            log.warning(f"No tracker of {self.url} answered: {e}")
            return ANNOUNCE_AT_LEAST_SECONDS
        self._answered = True
        log.info(f"{len(answer.peers)} peers and {answer.seeds} seeders for "
                 f"{os.path.basename(self.dest_path)}")
        for peer in answer.peers:
            handle.connect_peer(peer)
        return answer.again_after

    def _flush_part(self) -> None:
        if os.path.exists(self.part_path):
            with downloader._open(self.part_path, "r+b") as f:
                flush_to_drive(f)

    def _flush_in_turn(self, handle, size: int) -> int:
        """Write out what arrived. Returns how much of the image that is."""
        with downloader._turns.flush(self.device):
            if self.is_cancelled:
                raise downloader._Halted()
            before, began = handle.status().total_done, time.monotonic()
            with self._on_drive():
                self._flush_part()
            self._flush_at = downloader._next_flush(size, time.monotonic() - began)
            self._save_meta(before)
        return before

    def _raise_drive_errors(self, session) -> None:
        for alert in session.pop_alerts():
            error = getattr(alert, "error", None)
            if alert.what() not in ("file_error", "torrent_error", "file_rename_failed"):
                continue
            log.warning(f"libtorrent: {alert.message()}")
            code = error.value() if error is not None and hasattr(error, "value") else 0
            text = error.message() if error is not None and hasattr(error, "message") else ""
            system = os.name == "nt" and error.category().name() == "system" if code else False
            raise self._drive_error(OSError(0, text, self.part_path, code) if system
                                    else OSError(code, text or alert.message()))

    def _close_session(self, session, handle) -> None:
        """Return once libtorrent has let go of the file."""
        session.remove_torrent(handle)
        # However long the drive takes for the last of it: the file is not whole
        # before, and letting the session go meanwhile would hold up everything.
        while not any(a.what() == "torrent_removed" for a in session.pop_alerts()):
            time.sleep(0.02)
        if self._answered and self._torrent is not None:
            # So that nobody is sent here any more. Not waited for.
            threading.Thread(target=self._say_goodbye, name="_say_goodbye", daemon=True).start()

    def _say_goodbye(self) -> None:
        try:
            self._ask_trackers(self._torrent, "stopped", self.downloaded_bytes)
        except Exception as e:
            log.debug(f"The tracker was not told of the end: {e}")

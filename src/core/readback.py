"""Reading an image back from the drive, to tell whether it is still what was
written there.

What has been read or written lately is still in memory, and comparing that
says nothing about the stick. So this asks for the drive's own copy: on Windows
by opening the file past the cache, elsewhere by having the cache let go of it.
"""
import ctypes
import hashlib
import io
import mmap
import os
import threading
from typing import Callable, Optional

from src.core.downloader import sha256_of
from src.core.logger import log

BLOCK_BYTES = 4 * 1024 * 1024       # a multiple of every sector size there is


class Stopped(Exception):
    """The reading was called off."""


class Unreadable(Exception):
    """The file is there and could be opened, but the drive does not give all
    of it back."""


def _open_past_cache(path: str) -> io.FileIO:
    """Windows only. What is read has to go to memory that starts on a sector
    boundary, a whole number of sectors at a time."""
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    generic_read, share_all, open_existing = 0x80000000, 0x7, 3
    no_buffering, sequential = 0x20000000, 0x08000000
    handle = create(path, generic_read, share_all, None, open_existing,
                    no_buffering | sequential, None)
    if handle == wintypes.HANDLE(-1).value:
        code = ctypes.get_last_error()
        raise OSError(None, ctypes.FormatError(code), path, code)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise
    return io.FileIO(fd, "rb")


def _digest_past_cache(path: str, on_block: Callable[[int], None]) -> str:
    digest = hashlib.sha256()
    read = 0
    # Memory of its own starts on a page, which is a sector boundary too.
    with _open_past_cache(path) as fh, mmap.mmap(-1, BLOCK_BYTES) as block:
        view = memoryview(block)
        try:
            for size in iter(lambda: fh.readinto(view), 0):
                digest.update(view[:size])
                read += size
                on_block(read)
        finally:
            view.release()
    return digest.hexdigest()


class ReadBack:
    """One reading of one file. read() runs on a worker thread; stop() and the
    rest can be used from any other."""

    def __init__(self, path: str):
        self.path = path
        self.size = 0           # of the file, known once it has been opened
        self._stop = threading.Event()
        # Set while no thread has the file open: before, after, and for good
        # once stop() was called and this is set.
        self.idle = threading.Event()
        self.idle.set()

    @property
    def is_stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> threading.Event:
        """Read no further. The event returned is set once the file is closed."""
        self._stop.set()
        return self.idle

    def read(self, on_progress: Optional[Callable[[float], None]] = None) -> str:
        """The SHA-256 of the file. `on_progress` is told how much of it has
        been read, 0 to 1. Raises Stopped, Unreadable, or OSError when there
        is no opening it."""
        self.idle.clear()
        try:
            self._go_on()
            with open(self.path, "rb") as fh:
                self.size = os.fstat(fh.fileno()).st_size
            try:
                return self._digest(self.size, on_progress)
            except OSError as e:
                raise Unreadable(str(e)) from e
        finally:
            self.idle.set()

    def _digest(self, size: int, on_progress: Optional[Callable[[float], None]]) -> str:
        so_far = 0

        def on_block(read: int):
            nonlocal so_far
            so_far = read
            self._go_on()
            if on_progress and size:
                on_progress(min(1.0, read / size))

        if os.name == "nt":
            try:
                return _digest_past_cache(self.path, on_block)
            except OSError as e:
                # Not every filesystem driver can do that. The first block
                # tells; an error after it is about the file.
                if so_far:
                    raise
                log.info(f"Reading {self.path} through the cache: {e}")
        return sha256_of(self.path, on_block=on_block)

    def _go_on(self):
        if self._stop.is_set():
            raise Stopped

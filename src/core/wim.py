"""Windows' own image files, through wimlib: a .esd holds everything a Windows
setup disc does, compressed in a way nothing in Python reads.

wimlib is a C library, loaded where it is there: beside a build of VEIM, or
installed on the system. Where it is not, VEIM lists nothing that needs it.
"""
import ctypes
import ctypes.util
import functools
import importlib.util
import os
import sys
import threading
from typing import Callable, List, Optional

from src.core import paths
from src.core.logger import log

FOLDER = "wimlib"           # beside the program, see packaging/veim.spec
NAMES = {"win32": "libwim-15.dll", "darwin": "libwim.15.dylib"}
LZX, LZMS = 2, 3
_BOOT, _SOLID, _ALL = 1, 0x1000, -1
_WRITING = 12               # the progress message with numbers worth telling

_Text = ctypes.c_wchar_p if os.name == "nt" else ctypes.c_char_p
_Progress = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

_lock = threading.Lock()
_library: Optional[ctypes.CDLL] = None
_failed = False


# wimlib's codes for a file that is no good, as opposed to a disk that is not:
# damaged, of an unknown kind, or incomplete.
_BAD_INPUT = {2, 10, 13, 15, 16, 17, 18, 19, 20, 21, 25, 26, 27, 28, 33, 36, 43, 55, 56, 62, 65, 67,
              69, 73, 74, 84}


class WimError(Exception):
    """`bad_input`: another attempt with the same file ends the same way."""

    def __init__(self, reason: str, bad_input: bool = True):
        super().__init__(reason)
        self.bad_input = bad_input


def _text(value: str):
    return value if os.name == "nt" else os.fsencode(value)


def _candidates() -> List[str]:
    name = NAMES.get(sys.platform, "libwim.so.15")
    return [p for p in (os.path.join(paths.resource_dir(), FOLDER, name),
                        os.path.join(paths.resource_dir(), "build", FOLDER, name))
            if os.path.isfile(p)] + [n for n in (ctypes.util.find_library("wim"),) if n]


def library() -> Optional[ctypes.CDLL]:
    global _library, _failed
    with _lock:
        if _library is None and not _failed:
            for path in _candidates():
                try:
                    _library = _declared(ctypes.CDLL(path))
                    break
                except (OSError, AttributeError) as e:
                    log.info(f"{path} does not load: {e}")
            _failed = _library is None
        return _library


def _declared(lib: ctypes.CDLL) -> ctypes.CDLL:
    handle, number = ctypes.c_void_p, ctypes.c_int
    for name, result, arguments in (
            ("wimlib_open_wim", number, [_Text, number, ctypes.POINTER(handle)]),
            ("wimlib_create_new_wim", number, [number, ctypes.POINTER(handle)]),
            ("wimlib_free", None, [handle]),
            ("wimlib_get_image_name", _Text, [handle, number]),
            ("wimlib_extract_image", number, [handle, number, _Text, number]),
            ("wimlib_export_image", number, [handle, number, handle, _Text, _Text, number]),
            ("wimlib_write", number, [handle, _Text, number, number, ctypes.c_uint]),
            ("wimlib_get_error_string", _Text, [number]),
            ("wimlib_register_progress_function", None, [handle, _Progress, ctypes.c_void_p])):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


def available() -> bool:
    return library() is not None


def can_make_iso() -> bool:
    """Whether src/core/windows_image.py has all it needs. Here because the
    definitions ask, whose own tests have no Qt."""
    return _has_pycdlib() and available()


@functools.lru_cache(maxsize=None)
def _has_pycdlib() -> bool:
    # Asked for every edition of Windows, each time the catalog is brought up
    # to date, and each time it was looked for on the disk.
    return importlib.util.find_spec("pycdlib") is not None


class Wim:
    """An open image file. `step` is told how far a writing is, from 0 to 1;
    what it raises ends that, and is raised here."""

    def __init__(self, path: str = "", compression: int = 0,
                 step: Optional[Callable[[float], None]] = None):
        self._lib = library()
        if self._lib is None:
            raise WimError("wimlib is not here")
        self._handle, self._step, self._raised = ctypes.c_void_p(), step, None
        if path:
            self._do("open_wim", _text(path), 0, ctypes.byref(self._handle))
        else:
            self._do("create_new_wim", compression, ctypes.byref(self._handle))
        self._callback = _Progress(self._progress)      # kept, or it is collected
        self._lib.wimlib_register_progress_function(self._handle, self._callback, None)

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self._lib.wimlib_free(self._handle)

    def _progress(self, message: int, info: int, _context) -> int:
        try:
            if self._step:
                fraction = 0.0
                if message == _WRITING:
                    total, _streams, done = (ctypes.c_uint64 * 3).from_address(info)
                    fraction = done / total if total else 1.0
                self._step(min(fraction, 1.0))
            return 0
        except BaseException as e:      # must not pass through C
            self._raised = e
            return 1

    def _do(self, name: str, *arguments) -> None:
        code = getattr(self._lib, "wimlib_" + name)(*arguments)
        if self._raised is not None:
            raised, self._raised = self._raised, None
            raise raised
        if code:
            said = self._lib.wimlib_get_error_string(code)
            raise WimError(said if isinstance(said, str) else (said or b"").decode("utf-8", "replace"),
                           bad_input=code in _BAD_INPUT)

    @property
    def images(self) -> List[str]:
        """Their names. The first is number 1."""
        names = []
        while True:
            name = self._lib.wimlib_get_image_name(self._handle, len(names) + 1)
            if name is None:
                return names
            names.append(name if isinstance(name, str) else name.decode("utf-8", "replace"))

    def extract(self, image: int, folder: str) -> None:
        # Its files as they are: owners and attributes mean nothing on a disc.
        flags = 0x00000040 | 0x00100000
        self._do("extract_image", self._handle, image, _text(folder), flags)

    def export(self, images: List[int], path: str, compression: int, boot: int = 0,
               step: Optional[Callable[[float], None]] = None) -> None:
        """Write some of the images to a file of their own. `boot` is the one
        that starts."""
        with Wim(compression=compression, step=step) as out:
            for image in images:
                self._do("export_image", self._handle, image, out._handle, None, None,
                         _BOOT if image == boot else 0)
            threads = max(1, (os.cpu_count() or 2) - 1)
            out._do("write", out._handle, _text(path), _ALL, _SOLID if compression == LZMS else 0,
                    threads)

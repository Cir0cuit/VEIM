"""Reading images back from the drive, one after the other.

One at a time: a stick has one lane, and two readings share it. Each is
compared with what the project says about the file. For one where VEIM has no
such word - adopted, copied, or from a project that publishes no checksum - the
catalog is asked first, which can help only while that very release is the
current one. Failing that, VEIM's own first reading is what there is.
"""
import re
import threading
import time
from collections import deque
from typing import Callable, Deque, List, NamedTuple, Optional

from PySide6.QtCore import QObject, Signal

from src.core.logger import log
from src.core.readback import ReadBack, Stopped, Unreadable
from src.core.recipe_base import DistroRecipe
from src.core.ventoy_config import reason_of
from src.ui import workers

REPORT_SECONDS = 0.2


class Job(NamedTuple):
    ck: str
    path: str
    filename: str
    version: str
    expected: str               # the SHA-256 it should have, "" when unknown
    recipe: Optional[DistroRecipe] = None       # to ask when it is unknown
    flavor_id: str = ""
    own: str = ""               # what it had when it was first read


class Verdict(NamedTuple):
    intact: Optional[bool] = None   # None when there was nothing to compare with
    digest: str = ""                # what the file has
    published: str = ""             # the project's checksum, when it was looked up
    none_published: bool = False    # looked up, and there is none
    unchanged: bool = False         # intact only by VEIM's own first reading
    size_bytes: int = 0             # of what was read
    problem: str = ""               # why the file could not be read at all


def checksum(text: str) -> str:
    """A SHA-256 the way hashlib writes it, "" for anything else."""
    text = (text or "").strip().lower()
    return text if re.fullmatch(r"[0-9a-f]{64}", text) else ""


def look_up(job: Job) -> Verdict:
    """What the project publishes for exactly this file, as far as the catalog
    can tell. Only `published` and `none_published` are set."""
    if job.recipe is None:
        return Verdict()
    try:
        info = job.recipe.fetch_download_info(job.flavor_id)
    except Exception as e:
        log.info(f"No checksum to be had for {job.filename}: {e}")
        return Verdict()
    if (info.version, info.filename) != (job.version, job.filename):
        return Verdict()
    # That of an archive says nothing about the image that was in it.
    published = "" if info.archive else checksum(info.sha256)
    return Verdict(published=published, none_published=not info.sha256)


class Verifier(QObject):
    """Has no parent, and lives as long as the thread that may still report to
    it. A round is everything from the first one put into it until it is
    empty again."""

    progressed = Signal(str, object)    # ck; 0 to 1, None while it is looked up
    answered = Signal(object, object)   # Job, Verdict
    busy_changed = Signal(bool)
    finished = Signal()                 # the round is over
    _ended = Signal(object, object, object)     # ReadBack, Job, Verdict or None

    def __init__(self):
        super().__init__()
        self._jobs: Deque[Job] = deque()
        self._job: Optional[Job] = None         # the one under way
        self._reading: Optional[ReadBack] = None
        self._readings: List[ReadBack] = []
        self.asked = 0          # in this round
        self._ended.connect(self._on_ended)

    @property
    def is_busy(self) -> bool:
        return self._job is not None

    @property
    def pending(self) -> List[str]:
        """The keys of those without an answer, the one under way first."""
        return [job.ck for job in ([self._job] if self._job else []) + list(self._jobs)]

    def add(self, job: Job):
        if not self.is_busy:
            self.asked = 0
        self.asked += 1
        self._jobs.append(job)
        if not self.is_busy:
            self._next()
            self.busy_changed.emit(True)

    def drop(self, ck: str) -> bool:
        """Leave this one out, or break it off. False when it was not here."""
        if ck not in self.pending:
            return False
        self.asked -= 1
        self._jobs = deque(job for job in self._jobs if job.ck != ck)
        if self._job is not None and self._job.ck == ck:
            self._reading.stop()
            self._after()
        return True

    def stop(self) -> List[threading.Event]:
        """Break off everything. Each event is set once a file is closed."""
        self._jobs.clear()
        if self._job is not None:
            self._reading.stop()
            self._job = self._reading = None
            self.busy_changed.emit(False)
        return [reading.idle for reading in self._readings]

    # -- inside --------------------------------------------------------------

    def _next(self):
        job = self._job = self._jobs.popleft()
        reading = self._reading = ReadBack(job.path)
        # One that was broken off keeps its file open until the drive answers.
        self._readings = [r for r in self._readings if not r.idle.is_set()] + [reading]
        workers.start(self, self._work, job, reading)

    def _after(self):
        self._job = self._reading = None
        if self._jobs:
            self._next()
        else:
            self.busy_changed.emit(False)
            self.finished.emit()

    def _on_ended(self, reading: ReadBack, job: Job, verdict: Optional[Verdict]):
        if reading is not self._reading:
            return              # broken off meanwhile
        if verdict is not None:
            self.answered.emit(job, verdict)
        if reading is self._reading:        # the answer may have ended all of it
            self._after()

    # -- on the worker thread --------------------------------------------------

    def _work(self, job: Job, reading: ReadBack):
        try:
            verdict = self._verify(job, reading)
        except Stopped:
            verdict = None
        except Exception as e:
            log.exception(f"Verifying {job.filename} failed: {e}")
            verdict = Verdict(problem="It could not be verified. The log says why.")
        self._tell(self._ended, reading, job, verdict)

    def _verify(self, job: Job, reading: ReadBack) -> Verdict:
        expected, found = checksum(job.expected), Verdict()
        if not expected:
            self._tell(self.progressed, job.ck, None)
            found = look_up(job)
            expected = found.published
        by_own = not expected
        expected = expected or checksum(job.own)
        try:
            digest = reading.read(self._reporter(job, reading))
        except Unreadable as e:
            log.warning(f"The drive does not give {job.filename} back: {e}")
            return found._replace(intact=False)
        except OSError as e:
            return Verdict(problem=f"The file could not be opened: {reason_of(e)}.")
        if expected and digest != expected:
            log.warning(f"{job.filename} has the SHA-256 {digest}, and should have {expected}")
        return found._replace(intact=digest == expected if expected else None, digest=digest,
                              unchanged=by_own and digest == expected, size_bytes=reading.size)

    def _reporter(self, job: Job, reading: ReadBack) -> Callable[[float], None]:
        self._tell(self.progressed, job.ck, 0.0)
        last = time.monotonic()

        def report(fraction: float):
            nonlocal last
            if time.monotonic() - last >= REPORT_SECONDS and not reading.is_stopped:
                last = time.monotonic()
                self._tell(self.progressed, job.ck, fraction)
        return report

    @staticmethod
    def _tell(signal, *values):
        try:
            signal.emit(*values)
        except RuntimeError:
            pass                # the application is ending

"""Asking for the current release of many ISOs, a few at a time.

One thread and one set of requests per row, all at the same moment, made
mirrors turn some of them away, and rows fail for no reason of their own.
"""
import threading
from collections import deque
from typing import Deque, NamedTuple, Optional

from PySide6.QtCore import QObject, Signal

from src.core import connection
from src.core.downloader import CHECK_CONNECTION, is_offline_error
from src.core.logger import log
from src.core.recipe_base import DistroRecipe, ScrapeError
from src.ui import workers
from src.ui.explain import explain_lookup

WORKERS = 8
NO_CONNECTION = "No internet connection."
NO_RELEASE = "Couldn't find a current release - "

FAILED = "Failed"               # it could not be asked
UNAVAILABLE = "Unavailable"     # the recipe refused to serve a stale build


class Answer(NamedTuple):
    version: str                # or one of the two above
    reason: str = ""            # why it is one of them
    offline: bool = False       # nothing could be asked at all


class _Run:
    """Checks that are under way together. Whether there is a connection at
    all is found out once for all of them."""

    def __init__(self):
        self._lock = threading.Lock()
        self.online: Optional[bool] = None

    def is_offline(self) -> bool:
        """After a failure. Some recipes say no more than that a page could
        not be read, and one mirror that is down is not the whole internet."""
        with self._lock:
            if self.online is None:
                self.online = connection.is_online()
            return not self.online


class _Job(NamedTuple):
    run: _Run
    ck: str
    recipe: DistroRecipe
    flavor_id: str


class UpdateChecks(QObject):
    """Has no parent, and lives as long as the threads that may still report
    to it."""

    answered = Signal(str, object)      # the row's key, Answer

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._jobs: Deque[_Job] = deque()
        self._workers = 0
        self._run = _Run()

    def request(self, ck: str, recipe: DistroRecipe, flavor_id: str):
        """`answered` follows, on the thread of whoever listens."""
        with self._lock:
            if not self._workers:
                self._run = _Run()      # the last one is over
            self._jobs.append(_Job(self._run, ck, recipe, flavor_id))
            if self._workers >= WORKERS:
                return
            self._workers += 1
        workers.start(self, self._work)

    def close(self):
        """Ask nothing more. What is being asked now ends by itself."""
        with self._lock:
            self._jobs.clear()

    # -- on the worker threads ---------------------------------------------

    def _work(self):
        while True:
            with self._lock:
                if not self._jobs:
                    self._workers -= 1
                    return
                job = self._jobs.popleft()
            try:
                answer = self._ask(job)
            except Exception as e:
                log.exception(f"Checking {job.ck} failed: {e}")
                answer = Answer(FAILED)     # its row must not wait for ever
            try:
                self.answered.emit(job.ck, answer)
            except RuntimeError:
                pass            # the application is ending

    @staticmethod
    def _ask(job: _Job) -> Answer:
        if job.run.online is False:
            # Each would take its time to find out the same.
            return Answer(FAILED, NO_CONNECTION, True)
        name = f"{job.recipe.key} ({job.flavor_id})"
        try:
            info = job.recipe.fetch_download_info(job.flavor_id)
        except Exception as e:
            log.warning(f"Update check for {name} failed: {e}")
            if job.run.is_offline():
                return Answer(FAILED, NO_CONNECTION, True)
            refused = isinstance(e, ScrapeError) and not is_offline_error(e)
            # There is a connection, as has just been found out.
            reason = explain_lookup(e).replace(CHECK_CONNECTION, "It may be down: try again later.")
            if refused and reason.startswith(NO_RELEASE):
                reason = reason[len(NO_RELEASE):]       # the row says that itself
                reason = reason[:1].upper() + reason[1:]
            return Answer(UNAVAILABLE if refused else FAILED, reason)
        job.run.online = True
        return Answer(info.version)

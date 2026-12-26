"""Compute album reliability estimates in the background and cache them."""
import logging
import sqlite3
from typing import Dict, Optional, Tuple

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core.reliability_estimator import MIN_REPEATS, ReliabilityEstimate, estimate, summarize
from db.database import load_album_votes

logger = logging.getLogger(__name__)


class ReliabilityWorker(QThread):
    """Estimates one album's reliability on its own connection (reads only)."""

    def __init__(self, db_path: str, album_id: int, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.album_id = album_id
        self.result: Optional[ReliabilityEstimate] = None

    def run(self):
        try:
            conn = sqlite3.connect(self.db_path)
            try:
                media, winners, losers, weights = load_album_votes(conn.cursor(), self.album_id)
            finally:
                conn.close()
            self.result = estimate(winners, losers, len(media), weights=weights,
                                   cancelled=self.isInterruptionRequested)
        except Exception as e:
            logger.error(f"Could not estimate reliability of album {self.album_id}: {e}")


class ReliabilityService(QObject):
    """
    Latest estimate per album, shared by the tabs that show it.

    Runs one estimate at a time. While voting, an estimate is reused until
    enough votes were added to matter, because it is slow in huge albums.
    """
    updated = pyqtSignal(int)  # album_id

    def __init__(self, db_path: str, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self._cache: Dict[int, Tuple[Tuple[int, int], Optional[ReliabilityEstimate]]] = {}
        self._worker: Optional[ReliabilityWorker] = None
        self._running_for: Optional[Tuple[int, int]] = None
        self._next: Optional[Tuple[int, int, int]] = None
        self._closed = False

    def get(self, album_id: int, media: int, votes: int,
            exact: bool = False) -> Tuple[Optional[ReliabilityEstimate], bool]:
        """
        Return (latest estimate or None, whether the album has been estimated),
        and start a new estimate in the background if that one is outdated.

        Args:
            media, votes: the album's current counts
            exact: refresh after any change, not only after many new votes
        """
        if media < 2 or votes == 0:
            return None, True
        cached = self._cache.get(album_id)
        if cached is None or self._outdated(cached[0], media, votes, exact):
            self._request(album_id, media, votes)
        if cached is None or cached[0][0] != media:
            return None, False  # an estimate for other items says little about these
        return cached[1], True

    def describe(self, album_id: int, media: int, votes: int, rating_system: str,
                 exact: bool = False) -> Tuple[str, str, str]:
        """Texts to show for an album: (reliability, votes to target, consistency)."""
        if media < 2:
            return "Reliability: 0%", "Add media to calculate reliability", ""
        current, ready = self.get(album_id, media, votes, exact)
        if not ready:
            return "Reliability: calculating...", "", ""
        if current is None and votes:
            return "Reliability: unavailable", "", ""  # the estimate failed; see the log

        reliability, target, remaining = summarize(media, votes, rating_system, current)
        if target is None:
            votes_text = "94% reliability reached!"
        else:
            if remaining >= 100:
                remaining = round(remaining, -1)
            votes_text = f"Votes to {target}%: about {remaining}"
        consistency = ""
        if current and current.repeats >= MIN_REPEATS:
            consistency = (f"Same choice on repeated pairs: "
                           f"{100 * current.agreed / current.repeats:.0f}% of {current.repeats}")
        return f"Reliability: {reliability:.1f}%", votes_text, consistency

    @staticmethod
    def _outdated(counts, media, votes, exact) -> bool:
        if exact or media != counts[0] or votes < counts[1]:
            return (media, votes) != counts
        return votes - counts[1] >= max(10, counts[1] // 50)

    def invalidate(self):
        """Forget all estimates, e.g. after items were added or removed."""
        self._cache.clear()
        self._running_for = None  # drop the result of a running estimate

    def _request(self, album_id: int, media: int, votes: int):
        if self._closed:
            return
        if self._worker is not None:
            # Same album: whoever shows it asks again once this one is done
            if self._worker.album_id != album_id or self._running_for is None:
                self._next = (album_id, media, votes)
            return
        self._running_for = (media, votes)
        self._worker = ReliabilityWorker(self.db_path, album_id, self)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    def _on_finished(self):
        worker, counts = self._worker, self._running_for
        self._worker = self._running_for = None
        worker.wait()
        worker.deleteLater()
        if self._closed:
            return
        if counts is not None:
            self._cache[worker.album_id] = (counts, worker.result)
        if self._next:
            request, self._next = self._next, None
            self._request(*request)
        if counts is not None:
            self.updated.emit(worker.album_id)

    def shutdown(self):
        """Stop a running estimate before the application exits."""
        self._closed = True
        if self._worker is not None:
            self._worker.requestInterruption()
            self._worker.wait()

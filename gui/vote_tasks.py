"""Run vote changes on a worker thread behind a modal busy dialog."""
from typing import Callable, Iterable

from PyQt6.QtCore import QObject, QThread
from PyQt6.QtWidgets import QWidget

from core.media_workers import VoteDeleteWorker, VoteEditWorker
from gui.single_delete import show_busy_dialog


class _VoteTask(QObject):
    """
    Run a vote worker without blocking the UI.

    on_done(error_message) runs on the UI thread when the worker ends; the
    message is empty on success.
    """

    def __init__(self, parent: QWidget, worker: QThread, text: str, title: str,
                 on_done: Callable[[str], None]):
        super().__init__(parent)
        self._on_done = on_done
        self.worker = worker
        self.dialog = show_busy_dialog(parent, text, title)
        # A method of this QObject (UI thread), so delivery is queued
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_finished(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.worker.wait()
        self._on_done(self.worker.error)
        self.deleteLater()


class VoteDelete(_VoteTask):
    """Delete votes and rebuild the affected albums' ratings."""

    def __init__(self, parent: QWidget, db_path: str, vote_ids: Iterable[int],
                 on_done: Callable[[str], None]):
        worker = VoteDeleteWorker(vote_ids, db_path)
        count = len(worker.vote_ids)
        super().__init__(parent, worker, f"Deleting {count} vote{'' if count == 1 else 's'}…",
                         "Deleting", on_done)


class VoteEdit(_VoteTask):
    """Change one vote and rebuild its album's ratings."""

    def __init__(self, parent: QWidget, db_path: str, vote_id: int, winner_id: int,
                 weight: int, on_done: Callable[[str], None]):
        super().__init__(parent, VoteEditWorker(vote_id, winner_id, weight, db_path),
                         "Saving vote…", "Saving", on_done)

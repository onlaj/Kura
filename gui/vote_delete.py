"""Run a vote deletion on a worker thread behind a modal busy dialog."""
from typing import Callable, Iterable

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QWidget

from core.media_workers import VoteDeleteWorker
from gui.single_delete import show_busy_dialog


class VoteDelete(QObject):
    """
    Delete votes and rebuild the affected albums' ratings without blocking the UI.

    on_done(error_message) runs on the UI thread when the worker ends; the
    message is empty on success.
    """

    def __init__(self, parent: QWidget, db_path: str, vote_ids: Iterable[int],
                 on_done: Callable[[str], None]):
        super().__init__(parent)
        self._on_done = on_done
        self.worker = VoteDeleteWorker(vote_ids, db_path)
        count = len(self.worker.vote_ids)
        self.dialog = show_busy_dialog(parent, f"Deleting {count} vote{'' if count == 1 else 's'}…")
        # A method of this QObject (UI thread), so delivery is queued
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_finished(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.worker.wait()
        self._on_done(self.worker.error)
        self.deleteLater()

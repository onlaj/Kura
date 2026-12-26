"""Run a single media deletion on a worker thread behind a modal busy dialog."""
import os
from typing import Callable

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QProgressDialog, QWidget

from core.file_delete import DEFAULT_ATTEMPTS
from core.media_workers import MediaDeleteWorker


def show_busy_dialog(parent: QWidget, text: str, title: str = "Deleting") -> QProgressDialog:
    """
    Show a window-modal dialog without a cancel button while a worker runs.

    It blocks input to the window, so no vote can write to the database while
    the worker holds its write transaction. The replay cannot be interrupted
    midway, hence no cancelling.
    """
    dialog = QProgressDialog(text, "", 0, 0, parent)
    dialog.setCancelButton(None)
    dialog.setWindowTitle(title)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.setMinimumDuration(0)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.show()
    return dialog


class SingleMediaDelete(QObject):
    """
    Delete one media item (and optionally its file) without blocking the UI.

    After a delete, the album's ratings are rebuilt by replaying its votes.
    That takes time proportional to the album's vote count (over a second for
    ~150k votes), so it runs in MediaDeleteWorker behind a busy dialog.

    Callers must release in-app handles for the file (on the UI thread)
    before constructing this when delete_from_disk is True.

    on_done(deleted, error_message) runs on the UI thread when the worker ends.
    """

    def __init__(self, parent: QWidget, db_path: str, media_id: int, file_path: str,
                 delete_from_disk: bool, on_done: Callable[[bool, str], None]):
        super().__init__(parent)
        self._on_done = on_done
        self._deleted = False
        self._error = ""

        name = os.path.basename(file_path) if file_path else f"item {media_id}"
        self.dialog = show_busy_dialog(parent, f"Deleting {name}…")

        self.worker = MediaDeleteWorker(
            [(media_id, file_path)], delete_from_disk, db_path, attempts=DEFAULT_ATTEMPTS
        )
        # Slots are methods of this QObject (UI thread), so delivery is queued
        self.worker.file_deleted.connect(self._on_file_deleted)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_file_deleted(self, media_id: int, success: bool, error_message: str):
        self._deleted = success
        self._error = error_message

    def _on_finished(self, success_count: int, error_count: int):
        self.dialog.close()
        self.dialog.deleteLater()
        self.worker.wait()
        deleted = self._deleted or success_count > 0
        error = self._error or ("" if deleted else "Delete did not complete")
        self._on_done(deleted, error)
        self.deleteLater()

"""Review files found in synced folders before they are added to their albums."""
import logging
import os
from typing import Callable, List

from PyQt6.QtCore import QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QHeaderView,
                             QLabel, QMessageBox, QProgressDialog, QPushButton,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from core.folder_sync import still_new
from core.media_loader import ThreadedMediaLoader
from core.media_utils import thumbnail_icon
from core.media_workers import MediaAddWorker
from gui.missing_files_dialog import _format_size

logger = logging.getLogger(__name__)

THUMBNAIL_SIZE = QSize(128, 96)
MAX_THUMBNAILS = 300  # kept at once, as each takes up to 200 KB


class NewFilesAdd(QObject):
    """
    Add files to their albums on a worker thread behind a modal progress dialog.

    on_done(added_count) runs on the UI thread when all files were processed or
    the user cancelled.
    """

    def __init__(self, parent: QWidget, db, media_handler, files: List[dict],
                 on_done: Callable[[int], None]):
        super().__init__(parent)
        self._db_path = db.db_path
        self._media_handler = media_handler
        self._on_done = on_done
        self._added = 0
        self._processed = 0
        self._cancelled = False
        self.worker = None

        paths_by_album = {}
        for file in files:
            paths_by_album.setdefault(file['album_id'], []).append(file['path'])
        self._batches = list(paths_by_album.items())

        self.dialog = QProgressDialog("Adding new files...", "Cancel", 0, len(files), parent)
        self.dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.dialog.setAutoClose(False)
        self.dialog.setAutoReset(False)
        self.dialog.canceled.connect(self._cancel)
        self.dialog.show()
        self._start_next()

    def _start_next(self):
        if self._cancelled or not self._batches:
            self.dialog.canceled.disconnect(self._cancel)
            self.dialog.close()
            self.dialog.deleteLater()
            self._on_done(self._added)
            self.deleteLater()
            return
        album_id, paths = self._batches.pop(0)
        self._batch_size = len(paths)
        self.worker = MediaAddWorker(paths, self._media_handler, album_id, self._db_path)
        # Slots are methods of this QObject (UI thread), so delivery is queued
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _cancel(self):
        self._cancelled = True
        if self.worker:
            self.worker.cancel()

    def _on_progress(self, current: int, _total: int):
        if not self._cancelled:
            self.dialog.setValue(self._processed + current)

    def _on_finished(self, added_count: int, _skipped_count: int):
        self.worker.wait()
        self._added += added_count
        self._processed += self._batch_size
        self._start_next()


class NewFilesDialog(QDialog):
    """
    Lets the user add new files, relink them to missing ones, or ignore them.

    Closing the dialog changes nothing; the files are offered again next time.
    """

    files_changed = pyqtSignal()  # Emitted after files were added or relinked

    CHECK_COL = 0
    NAME_COL = 1
    FOLDER_COL = 2
    SIZE_COL = 3
    ALBUM_COL = 4
    ACTION_COL = 5

    def __init__(self, db, media_handler, new_files, parent=None):
        """
        Args:
            db: Database instance
            media_handler: MediaHandler instance
            new_files: New files as described in core.folder_sync
            parent: Parent widget
        """
        super().__init__(parent)
        self.db = db
        self.media_handler = media_handler
        self._add = None  # running background add
        self._loader = ThreadedMediaLoader()
        self._loader.media_loaded.connect(self._on_thumbnail_loaded)
        self._thumbnails = {}  # path -> items whose thumbnail was loaded (or failed)
        self._loading = {}  # path -> items
        # Decode only what is on screen, once scrolling pauses
        self._thumbnail_timer = QTimer(self)
        self._thumbnail_timer.setSingleShot(True)
        self._thumbnail_timer.setInterval(100)
        self._thumbnail_timer.timeout.connect(self._load_visible_thumbnails)

        self.setWindowTitle("New Files")
        self.setMinimumSize(850, 500)
        self._setup_ui()
        self._populate_table(new_files)

    def _setup_ui(self):
        layout = QVBoxLayout(self)

        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        self.hint_label = QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: #666; font-size: 11px;")
        layout.addWidget(self.hint_label)

        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(["", "Filename", "Folder", "Size", "Album", "Action"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.NAME_COL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.FOLDER_COL, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setIconSize(THUMBNAIL_SIZE)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalScrollBar().valueChanged.connect(self._queue_thumbnails)
        self._text_row_height = self.table.verticalHeader().defaultSectionSize()
        layout.addWidget(self.table)

        select_layout = QHBoxLayout()
        self.btn_select_all = QPushButton("Select All")
        self.btn_deselect_all = QPushButton("Deselect All")
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        self.btn_deselect_all.clicked.connect(lambda: self._set_all_checked(False))
        self.show_thumbnails = QCheckBox("Show thumbnails")
        self.show_thumbnails.toggled.connect(self._on_show_thumbnails_toggled)
        select_layout.addWidget(self.btn_select_all)
        select_layout.addWidget(self.btn_deselect_all)
        select_layout.addWidget(self.show_thumbnails)
        select_layout.addStretch()
        layout.addLayout(select_layout)

        action_layout = QHBoxLayout()
        self.btn_add = QPushButton("Add Selected")
        self.btn_add.setToolTip("Add the selected files to the album, or relink them where the Action says so")
        self.btn_ignore = QPushButton("Never Add Selected")
        self.btn_ignore.setToolTip(
            "Leave the selected files out and do not offer them again. Files on disk "
            "are not touched. Undo this under Synced Folders in the Albums tab."
        )
        self.btn_close = QPushButton("Not Now")
        self.btn_close.setToolTip("Close without making any changes")
        self.btn_add.clicked.connect(self._add_selected)
        self.btn_ignore.clicked.connect(self._ignore_selected)
        self.btn_close.clicked.connect(self.accept)
        action_layout.addWidget(self.btn_add)
        action_layout.addWidget(self.btn_ignore)
        action_layout.addStretch()
        action_layout.addWidget(self.btn_close)
        layout.addLayout(action_layout)

    def _populate_table(self, new_files):
        # Files that need a decision go first
        new_files = sorted(new_files, key=lambda f: (f['match'] is None, not f['uncertain']))
        self.table.setRowCount(len(new_files))
        for row, file in enumerate(new_files):
            # Equal size alone is a guess, so relinking those takes a deliberate tick
            checked = file['match_kind'] != 'renamed'
            check_item = QTableWidgetItem()
            check_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check_item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.table.setItem(row, self.CHECK_COL, check_item)

            name_item = QTableWidgetItem(os.path.basename(file['path']))
            name_item.setData(Qt.ItemDataRole.UserRole, file)
            name_item.setToolTip(file['path'])
            self.table.setItem(row, self.NAME_COL, name_item)

            folder_item = QTableWidgetItem(os.path.dirname(file['path']))
            folder_item.setToolTip(file['path'])
            self.table.setItem(row, self.FOLDER_COL, folder_item)
            self.table.setItem(row, self.SIZE_COL, QTableWidgetItem(_format_size(file['file_size'])))
            self.table.setItem(row, self.ALBUM_COL, QTableWidgetItem(file['album_name']))

            if file['match']:
                self.table.setCellWidget(row, self.ACTION_COL, self._create_action_box(file))
            else:
                action_item = QTableWidgetItem("Add")
                if file['uncertain']:
                    action_item.setText("Add (possibly renamed)")
                    action_item.setToolTip(
                        "Several missing or new files have this size, so it is unclear whether this "
                        "is one of them. Adding it starts without votes."
                    )
                self.table.setItem(row, self.ACTION_COL, action_item)

        # Once, as columns in ResizeToContents mode are measured again on every
        # item change, which takes minutes for thousands of files
        for col in (self.CHECK_COL, self.SIZE_COL, self.ALBUM_COL, self.ACTION_COL):
            self.table.resizeColumnToContents(col)
        self.table.setColumnHidden(self.ALBUM_COL, len({f['album_id'] for f in new_files}) < 2)
        self._update_labels()

    @staticmethod
    def _create_action_box(file):
        old_path = file['match']['original_path']
        box = QComboBox()
        if file['match_kind'] == 'moved':
            box.addItem("Relink moved file, keep votes")
            reason = "has the same name and size"
        else:
            box.addItem(f"Relink {file['match']['filename']}, keep votes")
            reason = "has the same size and type, so it may have been renamed"
        box.addItem("Add as a new file")
        box.setToolTip(f"A missing file {reason}:\n{old_path}")
        return box

    def _files(self):
        return [self.table.item(row, self.NAME_COL).data(Qt.ItemDataRole.UserRole)
                for row in range(self.table.rowCount())]

    def _update_labels(self):
        files = self._files()
        albums = {f['album_name'] for f in files}
        where = f" for the album “{albums.pop()}”" if len(albums) == 1 else ""
        self.info_label.setTextFormat(Qt.TextFormat.PlainText)
        self.info_label.setText(
            f"{len(files)} new file{'s' if len(files) != 1 else ''} found in synced folders{where}."
        )
        hint = "Nothing is changed unless you choose an action below."
        if any(f['match'] for f in files):
            hint += (" Some of these look like files that are missing from the album. Relinking keeps "
                     "their votes. Files matched only by size are not selected, so check those first.")
        self.hint_label.setText(hint)

    def _set_all_checked(self, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.table.rowCount()):
            self.table.item(row, self.CHECK_COL).setCheckState(state)

    def _selected(self):
        """Get (file, whether to relink it) for all checked rows."""
        selected = []
        for row, file in enumerate(self._files()):
            if self.table.item(row, self.CHECK_COL).checkState() == Qt.CheckState.Checked:
                box = self.table.cellWidget(row, self.ACTION_COL)
                selected.append((file, box is not None and box.currentIndex() == 0))
        if not selected:
            QMessageBox.information(self, "Nothing Selected", "Please select at least one file first.")
        return selected

    def _remove_handled_rows(self):
        """Remove rows that are now in their album or ignored; close if none are left."""
        remaining = {(f['album_id'], f['path']) for f in still_new(self.db, self._files())}
        if not remaining:
            self.accept()
            return
        self._loader.stop()
        self._loading = {}
        self._thumbnails = {}
        self.table.setUpdatesEnabled(False)
        for row in range(self.table.rowCount() - 1, -1, -1):
            item = self.table.item(row, self.NAME_COL)
            file = item.data(Qt.ItemDataRole.UserRole)
            if (file['album_id'], file['path']) not in remaining:
                self.table.removeRow(row)
        self.table.setUpdatesEnabled(True)
        self._update_labels()
        self._queue_thumbnails()

    def _add_selected(self):
        selected = self._selected()
        if not selected:
            return

        relinked = 0
        failed = []
        for file, relink in selected:
            if relink:
                if self.db.update_media_path(file['match']['id'], file['path']):
                    relinked += 1
                else:
                    failed.append(file['path'])
        if failed:
            QMessageBox.warning(
                self, "Relinking Incomplete",
                f"{len(failed)} file{'s' if len(failed) != 1 else ''} could not be relinked."
            )

        to_add = [file for file, relink in selected if not relink]
        if to_add:
            self._add = NewFilesAdd(self, self.db, self.media_handler, to_add,
                                    lambda added: self._on_add_done(added + relinked))
        else:
            self._on_add_done(relinked)

    def _on_add_done(self, changed_count: int):
        self._add = None
        if changed_count:
            self.files_changed.emit()
        self._remove_handled_rows()

    def _ignore_selected(self):
        paths_by_album = {}
        for file, _ in self._selected():
            paths_by_album.setdefault(file['album_id'], []).append(file['path'])
        for album_id, paths in paths_by_album.items():
            self.db.ignore_files(album_id, paths)
        if paths_by_album:
            self._remove_handled_rows()

    # ------------------------------------------------------------------
    # Thumbnails
    # ------------------------------------------------------------------

    def _on_show_thumbnails_toggled(self, checked):
        self._loader.stop()
        self._loading = {}
        self._thumbnails = {}
        height = THUMBNAIL_SIZE.height() + 8 if checked else self._text_row_height
        blank = thumbnail_icon(None, THUMBNAIL_SIZE)  # reserves the space
        self.table.verticalHeader().setDefaultSectionSize(height)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.NAME_COL)
            item.setData(Qt.ItemDataRole.DecorationRole, blank if checked else None)
        self._queue_thumbnails()

    def _queue_thumbnails(self, *_args):
        if self.show_thumbnails.isChecked():
            self._thumbnail_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._queue_thumbnails()

    def _load_visible_thumbnails(self):
        if not self.show_thumbnails.isChecked() or not self.table.rowCount():
            return
        first = max(0, self.table.rowAt(0))
        last = self.table.rowAt(self.table.viewport().height() - 1)
        if last < 0:
            last = self.table.rowCount() - 1

        visible = {}
        for row in range(first, last + 1):
            item = self.table.item(row, self.NAME_COL)
            visible.setdefault(item.data(Qt.ItemDataRole.UserRole)['path'], []).append(item)

        if len(self._thumbnails) > MAX_THUMBNAILS:
            blank = thumbnail_icon(None, THUMBNAIL_SIZE)
            for path in [p for p in self._thumbnails if p not in visible]:
                for item in self._thumbnails.pop(path):
                    item.setIcon(blank)

        self._loading = {
            path: items for path, items in visible.items()
            if len(self._thumbnails.get(path, ())) < len(items)
        }
        if self._loading:
            self._loader.load_media_batch([(None, path, None, None) for path in self._loading])

    def _on_thumbnail_loaded(self, result):
        if result.generation != self._loader.generation or result.file_path not in self._loading:
            return
        items = self._loading.pop(result.file_path)
        self._thumbnails[result.file_path] = items
        if result.thumbnail is not None:
            icon = thumbnail_icon(result.thumbnail, THUMBNAIL_SIZE, self.devicePixelRatioF())
            for item in items:
                item.setIcon(icon)

    def done(self, result):
        self._thumbnail_timer.stop()
        self._loader.stop()
        super().done(result)
